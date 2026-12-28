#!/usr/bin/env python3
"""星链模板回归测试（stdlib unittest，零依赖）。

跑法:  python3 -m unittest discover -s tests -v     （在模板目录下）
覆盖: 并发原子性 / 断线恢复 / 权限边界 / 长任务心跳与超时 / 状态机 / 畸形输入。
每个用例组起独立服务子进程 + 临时任务目录，不碰真实 tasks/。
"""
import concurrent.futures as cf
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEY = "test-key-0123456789abcdef"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, tasks_dir, max_perm="write", timeout="1800", key=KEY, extra_env=None):
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.tasks_dir = Path(tasks_dir)
        env = {**os.environ, "XINGLIAN_TASKS_DIR": str(tasks_dir),
               "XINGLIAN_MAX_PERMISSION": max_perm,
               "XINGLIAN_RUNNING_TIMEOUT_SEC": str(timeout)}
        if key is None:
            env.pop("XINGLIAN_KEY", None)
        else:
            env["XINGLIAN_KEY"] = key
        env.update(extra_env or {})
        self._log = open(Path(tasks_dir).parent / f"server-{self.port}.log", "w+")
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "agent.py"), "--port", str(self.port)],
            env=env, stdout=self._log, stderr=subprocess.STDOUT, text=True)

    def wait_ready(self, secs=10):
        deadline = time.time() + secs
        while time.time() < deadline:
            if self.proc.poll() is not None:
                self._log.seek(0)
                raise RuntimeError(f"server exited rc={self.proc.returncode}: {self._log.read()}")
            code, _ = self.call("GET", "/health")
            if code == 200:
                return self
            time.sleep(0.05)
        raise RuntimeError("server not ready")

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self._log.close()

    def call(self, method, path, body=None, key=KEY, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        headers = {"Content-Type": "application/json"}
        if key:
            headers["X-Xinglian-Key"] = key
        req = urllib.request.Request(self.base + path, method=method, data=data, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read().decode() or "{}")
            except Exception:
                return e.code, {}
        except Exception as e:  # 连接被断等：用 -1 暴露，测试应断言不出现
            return -1, {"exc": f"{type(e).__name__}: {e}"}

    def mk(self, task_id, permission="readonly", **kw):
        return self.call("POST", "/task", {"from": "tester", "title": kw.pop("title", "t"),
                                           "instruction": "do it", "permission": permission,
                                           "task_id": task_id, **kw})

    def task_file(self, task_id):
        return json.loads((self.tasks_dir / f"{task_id}.json").read_text(encoding="utf-8"))

    def backdate(self, task_id, seconds, field="heartbeat_at"):
        p = self.tasks_dir / f"{task_id}.json"
        t = json.loads(p.read_text(encoding="utf-8"))
        t[field] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(time.time() - seconds))
        p.write_text(json.dumps(t, ensure_ascii=False), encoding="utf-8")


def complete_py(tasks_dir, *args, claimed_by=None):
    env = {**os.environ, "XINGLIAN_TASKS_DIR": str(tasks_dir)}
    if claimed_by is not None:
        env["XINGLIAN_CLAIMED_BY"] = claimed_by
    return subprocess.run([sys.executable, str(ROOT / "complete.py"), *args],
                          env=env, capture_output=True, text=True, timeout=30)


class Base(unittest.TestCase):
    max_perm = "write"
    timeout = "1800"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tasks = Path(self.tmp.name) / "tasks"
        self.srv = Server(self.tasks, max_perm=self.max_perm, timeout=self.timeout).wait_ready()

    def tearDown(self):
        self.srv.stop()
        self.tmp.cleanup()


class PermissionTests(Base):
    def test_over_max_queued_awaiting_approval(self):
        # v0.5：超上限入队待 OWNER 逐条审批，不再 403 丢弃；未批准认领不了
        code, body = self.srv.mk("p-merge", permission="merge")
        self.assertEqual(code, 201)
        self.assertEqual(body["status"], "awaiting_approval")
        self.assertIn("exceeds", body["approval_reason"])
        self.assertEqual(self.srv.call("POST", "/complete",
                                       {"task_id": "p-merge", "status": "running"})[0], 409)
        self.assertNotEqual(complete_py(self.tasks, "p-merge", "running").returncode, 0)

    def test_at_and_below_max_ok(self):
        self.assertEqual(self.srv.mk("p-write", permission="write")[0], 201)
        self.assertEqual(self.srv.mk("p-ro", permission="readonly")[0], 201)
        self.assertEqual(self.srv.mk("p-default", permission=None)[0], 201)  # 缺省 readonly

    def test_permission_case_and_bogus_400(self):
        for bad in ("WRITE", "Write", "admin", " write", "write ", 123, ["write"]):
            code, _ = self.srv.call("POST", "/task", {"from": "a", "title": "t",
                                                      "instruction": "x", "permission": bad})
            self.assertEqual(code, 400, bad)

    def test_sender_cannot_self_escalate_via_extra_fields(self):
        for i, extra in enumerate(({"max_permission": "merge"}, {"XINGLIAN_MAX_PERMISSION": "merge"},
                      {"approved_by": "theo"}, {"role": "admin"})):
            code, body = self.srv.mk(f"p-esc-{i}", permission="merge", **extra)
            self.assertEqual(code, 201, extra)
            self.assertEqual(body["status"], "awaiting_approval", extra)  # 自升字段忽略，仍待审批

    def test_complete_cannot_change_permission(self):
        self.srv.mk("p-c", permission="readonly")
        code, _ = self.srv.call("POST", "/complete",
                                {"task_id": "p-c", "status": "running", "permission": "merge",
                                 "from": "theo", "instruction": "rm -rf"})
        self.assertEqual(code, 200)
        t = self.srv.task_file("p-c")
        self.assertEqual(t["permission"], "readonly")
        self.assertEqual(t["from"], "tester")
        self.assertEqual(t["instruction"], "do it")

    def test_wrong_and_missing_key_401_everywhere(self):
        self.srv.mk("p-k")
        for key in ("wrong-key", None, ""):
            self.assertEqual(self.srv.call("GET", "/health", key=key)[0], 401)
            self.assertEqual(self.srv.call("POST", "/task", {"from": "a", "title": "t",
                                                             "instruction": "x"}, key=key)[0], 401)
            self.assertEqual(self.srv.call("GET", "/status?task_id=p-k", key=key)[0], 401)
            self.assertEqual(self.srv.call("POST", "/complete",
                                           {"task_id": "p-k", "status": "done"}, key=key)[0], 401)
            self.assertEqual(self.srv.call("POST", "/heartbeat",
                                           {"task_id": "p-k"}, key=key)[0], 401)


class MaxPermissionMatrixTests(unittest.TestCase):
    def test_each_max_level(self):
        order = ["readonly", "write", "merge"]
        for max_perm in order:
            with tempfile.TemporaryDirectory() as td:
                srv = Server(Path(td) / "tasks", max_perm=max_perm).wait_ready()
                try:
                    for perm in order:
                        code, body = srv.mk(f"m-{perm}", permission=perm)
                        self.assertEqual(code, 201, f"max={max_perm} perm={perm}")
                        expect = "pending" if order.index(perm) <= order.index(max_perm) else "awaiting_approval"
                        self.assertEqual(body["status"], expect, f"max={max_perm} perm={perm}")
                    code, health = srv.call("GET", "/health")
                    self.assertEqual(health["max_permission"], max_perm)
                finally:
                    srv.stop()


class StartupFailClosedTests(unittest.TestCase):
    def assert_refuses(self, **kw):
        with tempfile.TemporaryDirectory() as td:
            srv = Server(Path(td) / "tasks", **kw)
            try:
                rc = srv.proc.wait(timeout=5)
                self.assertNotEqual(rc, 0, kw)
            finally:
                srv.stop()

    def test_no_key_refuses(self):
        self.assert_refuses(key=None)

    def test_blank_key_refuses(self):
        self.assert_refuses(key="   ")

    def test_invalid_max_permission_refuses(self):
        for bad in ("admin", "WRITE", "write ", "", "all"):
            self.assert_refuses(max_perm=bad)

    def test_invalid_timeout_refuses(self):
        for bad in ("abc", "0", "-5", ""):
            self.assert_refuses(timeout=bad)


class MalformedInputTests(Base):
    def test_non_dict_body_400_not_disconnect(self):
        for raw in (b"[1,2]", b'"hello"', b"123", b"null", b"{bad json"):
            code, _ = self.srv.call("POST", "/task", raw=raw)
            self.assertEqual(code, 400, raw)

    def test_bad_task_ids_400(self):
        for bad in ("../evil", "a/b", "a" * 65, "a" * 300, "has space", "dot.name", ""):
            code, _ = self.srv.call("POST", "/task", {"from": "a", "title": "t",
                                                      "instruction": "x", "task_id": bad or None})
            # 空 task_id 视为自动生成（201）；其余必须 400 且有响应
            self.assertEqual(code, 201 if bad == "" else 400, bad)

    def test_non_string_fields_400(self):
        for body in ({"from": 1, "title": "t", "instruction": "x"},
                     {"from": "a", "title": ["t"], "instruction": "x"},
                     {"from": "a", "title": "t", "instruction": {"x": 1}},
                     {"from": "a", "title": "t"},
                     {"title": "t", "instruction": "x"}):
            self.assertEqual(self.srv.call("POST", "/task", body)[0], 400, body)

    def test_complete_garbage_status_400(self):
        self.srv.mk("bad-1")
        code, _ = self.srv.call("POST", "/complete", {"task_id": "bad-1", "status": "banana"})
        self.assertEqual(code, 400)
        self.assertEqual(self.srv.task_file("bad-1")["status"], "pending")

    def test_complete_py_garbage_and_traversal(self):
        self.srv.mk("bad-2")
        r = complete_py(self.tasks, "bad-2", "banana", "x")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.srv.task_file("bad-2")["status"], "pending")
        # 任务目录外放一个诱饵文件，../ 必须被拒且不改它
        evil = Path(self.tmp.name) / "evil.json"
        evil.write_text(json.dumps({"task_id": "evil", "status": "pending"}))
        r = complete_py(self.tasks, "../evil", "done", "pwned")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(json.loads(evil.read_text())["status"], "pending")


class StateMachineTests(Base):
    def test_terminal_immutable(self):
        for term in ("done", "failed", "rejected"):
            tid = f"term-{term}"
            self.srv.mk(tid)
            self.assertEqual(self.srv.call("POST", "/complete",
                                           {"task_id": tid, "status": term, "result": "r"})[0], 200)
            for nxt in ("running", "done", "failed", "rejected"):
                code, resp = self.srv.call("POST", "/complete", {"task_id": tid, "status": nxt})
                self.assertEqual(code, 409, f"{term}->{nxt}")
                self.assertEqual(resp["status"], term)
            self.assertEqual(self.srv.task_file(tid)["status"], term)
            r = complete_py(self.tasks, tid, "running")
            self.assertNotEqual(r.returncode, 0)

    def test_pending_direct_terminal_and_claim(self):
        self.srv.mk("sm-1")
        self.assertEqual(self.srv.call("POST", "/complete",
                                       {"task_id": "sm-1", "status": "done", "result": "fast"})[0], 200)
        self.srv.mk("sm-2")
        self.assertEqual(self.srv.call("POST", "/complete",
                                       {"task_id": "sm-2", "status": "running"})[0], 200)
        t = self.srv.task_file("sm-2")
        self.assertTrue(t["claimed_at"] and t["heartbeat_at"])
        # running -> running（重复认领/刷新）允许
        self.assertEqual(self.srv.call("POST", "/complete",
                                       {"task_id": "sm-2", "status": "running"})[0], 200)


class ConcurrencyTests(Base):
    def test_concurrent_distinct_tasks_no_loss(self):
        n = 40
        with cf.ThreadPoolExecutor(20) as ex:
            codes = [c for c, _ in ex.map(lambda i: self.srv.mk(f"dist-{i}", title=f"d{i}"), range(n))]
        self.assertEqual(codes.count(201), n)
        files = list(self.tasks.glob("dist-*.json"))
        self.assertEqual(len(files), n)
        for f in files:  # 全部可解析、无半写
            json.loads(f.read_text(encoding="utf-8"))

    def test_concurrent_same_task_id_exactly_one_wins(self):
        n = 20
        with cf.ThreadPoolExecutor(n) as ex:
            results = list(ex.map(lambda i: self.srv.mk("dup-1", title=f"t{i}"), range(n)))
        codes = [c for c, _ in results]
        self.assertEqual(codes.count(201), 1, codes)
        self.assertEqual(codes.count(409), n - 1, codes)
        t = self.srv.task_file("dup-1")
        self.assertIn(t["title"], {f"t{i}" for i in range(n)})

    def test_complete_race_done_never_overwritten(self):
        for rnd in range(30):
            tid = f"race-{rnd}"
            self.srv.mk(tid)
            self.srv.call("POST", "/complete", {"task_id": tid, "status": "running"})
            with cf.ThreadPoolExecutor(2) as ex:
                list(ex.map(lambda s: self.srv.call(
                    "POST", "/complete", {"task_id": tid, "status": s, "result": "R"}),
                    ["done", "running"]))
            self.assertEqual(self.srv.task_file(tid)["status"], "done", f"round {rnd}")

    def test_heartbeat_vs_done_race(self):
        for rnd in range(20):
            tid = f"hb-race-{rnd}"
            self.srv.mk(tid)
            self.srv.call("POST", "/complete", {"task_id": tid, "status": "running"})
            with cf.ThreadPoolExecutor(2) as ex:
                list(ex.map(lambda fn: fn(), [
                    lambda: self.srv.call("POST", "/heartbeat", {"task_id": tid, "progress": "p"}),
                    lambda: self.srv.call("POST", "/complete",
                                          {"task_id": tid, "status": "done", "result": "R"}),
                ]))
            t = self.srv.task_file(tid)
            self.assertEqual(t["status"], "done", f"round {rnd}")
            self.assertEqual(t["result"], "R")

    def test_complete_py_parallel_processes(self):
        # 10 个进程并发回写不同任务：无丢失
        for i in range(10):
            self.srv.mk(f"cp-{i}")
        with cf.ThreadPoolExecutor(10) as ex:
            rcs = [r.returncode for r in ex.map(
                lambda i: complete_py(self.tasks, f"cp-{i}", "done", f"r{i}"), range(10))]
        self.assertEqual(rcs, [0] * 10)
        for i in range(10):
            t = self.srv.task_file(f"cp-{i}")
            self.assertEqual((t["status"], t["result"]), ("done", f"r{i}"))
        # 10 个进程并发回写同一任务终态：恰好一个成功
        self.srv.mk("cp-same")
        with cf.ThreadPoolExecutor(10) as ex:
            rcs = [r.returncode for r in ex.map(
                lambda i: complete_py(self.tasks, "cp-same", "done", f"winner-{i}"), range(10))]
        self.assertEqual(rcs.count(0), 1, rcs)
        t = self.srv.task_file("cp-same")
        self.assertEqual(t["status"], "done")
        self.assertRegex(t["result"], r"^winner-\d$")

    def test_mixed_http_and_file_write_race(self):
        for rnd in range(15):
            tid = f"mix-{rnd}"
            self.srv.mk(tid)
            self.srv.call("POST", "/complete", {"task_id": tid, "status": "running"})
            with cf.ThreadPoolExecutor(2) as ex:
                futs = [ex.submit(lambda: self.srv.call(
                            "POST", "/complete", {"task_id": tid, "status": "done", "result": "http"})),
                        ex.submit(lambda: complete_py(self.tasks, tid, "failed", "file"))]
                [f.result() for f in futs]
            t = self.srv.task_file(tid)  # 恰好一个终态胜出，文件完整
            self.assertIn(t["status"], ("done", "failed"), f"round {rnd}: {t}")


class RecoveryTests(Base):
    timeout = "3"

    def restart(self):
        self.srv.stop()
        self.srv = Server(self.tasks, max_perm=self.max_perm, timeout=self.timeout).wait_ready()

    def test_pending_and_fresh_running_survive_restart(self):
        self.srv.mk("rec-pending")
        self.srv.mk("rec-running")
        self.srv.call("POST", "/complete", {"task_id": "rec-running", "status": "running"})
        self.restart()
        self.assertEqual(self.srv.call("GET", "/status?task_id=rec-pending")[1]["status"], "pending")
        self.assertEqual(self.srv.call("GET", "/status?task_id=rec-running")[1]["status"], "running")

    def test_stale_running_recovered_on_restart(self):
        self.srv.mk("rec-stale")
        self.srv.call("POST", "/complete", {"task_id": "rec-stale", "status": "running"})
        self.srv.stop()
        self.srv.backdate("rec-stale", 3600)  # 模拟执行方崩溃 1 小时
        self.srv = Server(self.tasks, max_perm=self.max_perm, timeout=self.timeout).wait_ready()
        code, resp = self.srv.call("GET", "/result?task_id=rec-stale")
        self.assertEqual(code, 200)
        self.assertEqual(resp["status"], "failed")
        self.assertTrue(resp["timed_out"])
        self.assertIn("stale_running_timeout", resp["error"])

    def test_stale_lazy_recovery_without_restart(self):
        self.srv.mk("rec-lazy")
        self.srv.call("POST", "/complete", {"task_id": "rec-lazy", "status": "running"})
        self.srv.backdate("rec-lazy", 3600)
        code, resp = self.srv.call("GET", "/status?task_id=rec-lazy")
        self.assertEqual(resp["status"], "failed")
        self.assertTrue(resp["timed_out"])

    def test_legacy_task_without_heartbeat_field(self):
        # v0.1 旧任务文件：无 heartbeat_at/claimed_at，靠 updated_at 判 stale
        legacy = {"task_id": "legacy-1", "from": "muse", "title": "old", "instruction": "x",
                  "context": "", "permission": "readonly", "status": "running",
                  "result": None, "error": None,
                  "created_at": "2026-12-17T00:00:00+0800",
                  "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z",
                                              time.localtime(time.time() - 3600))}
        (self.tasks / "legacy-1.json").write_text(json.dumps(legacy))
        code, resp = self.srv.call("GET", "/status?task_id=legacy-1")
        self.assertEqual(resp["status"], "failed")

    def test_corrupt_file_does_not_break_service_or_list(self):
        self.srv.mk("ok-1")
        (self.tasks / "corrupt.json").write_text("{not json")
        code, health = self.srv.call("GET", "/health")
        self.assertEqual(code, 200)
        self.assertGreaterEqual(health["tasks"]["corrupt"], 1)
        self.assertEqual(self.srv.call("GET", "/status?task_id=ok-1")[0], 200)
        self.assertEqual(self.srv.call("GET", "/status?task_id=corrupt")[0], 400)
        r = complete_py(self.tasks, "--list")
        self.assertEqual(r.returncode, 0)
        self.assertIn("ok-1", r.stdout)
        self.assertIn("corrupt", r.stderr)


class HeartbeatTests(Base):
    timeout = "3"

    def test_status_pending_heartbeat_age_null_queue_age_present(self):
        # v0.4 §12：未认领任务 heartbeat_at=null → heartbeat_age_sec=null，
        # 队列等待时长单独以 queue_age_sec 表达。
        self.srv.mk("st-pending")
        code, st = self.srv.call("GET", "/status?task_id=st-pending")
        self.assertEqual(code, 200)
        self.assertIsNone(st["heartbeat_at"])
        self.assertIsNone(st["heartbeat_age_sec"])
        self.assertIsNotNone(st["queue_age_sec"])
        self.assertGreaterEqual(st["queue_age_sec"], 0)

    def test_heartbeat_requires_running(self):
        self.srv.mk("hb-1")
        self.assertEqual(self.srv.call("POST", "/heartbeat", {"task_id": "hb-1"})[0], 409)
        self.srv.call("POST", "/complete", {"task_id": "hb-1", "status": "done", "result": "r"})
        self.assertEqual(self.srv.call("POST", "/heartbeat", {"task_id": "hb-1"})[0], 409)
        self.assertEqual(self.srv.call("POST", "/heartbeat", {"task_id": "nope"})[0], 404)

    def test_heartbeat_updates_fields_and_progress(self):
        self.srv.mk("hb-2")
        self.srv.call("POST", "/complete", {"task_id": "hb-2", "status": "running"})
        code, resp = self.srv.call("POST", "/heartbeat",
                                   {"task_id": "hb-2", "progress": "step 3/10"})
        self.assertEqual(code, 200)
        self.assertTrue(resp["heartbeat_at"])
        code, st = self.srv.call("GET", "/status?task_id=hb-2")
        self.assertEqual(st["progress"], "step 3/10")
        self.assertIsNotNone(st["heartbeat_age_sec"])
        self.assertLess(st["heartbeat_age_sec"], 3)
        code, res = self.srv.call("GET", "/result?task_id=hb-2")
        self.assertEqual(code, 202)
        self.assertEqual(res["progress"], "step 3/10")
        # complete.py 心跳同样可用
        r = complete_py(self.tasks, "hb-2", "heartbeat", "step 4/10")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.srv.task_file("hb-2")["progress"], "step 4/10")

    def test_heartbeat_keeps_long_task_alive_then_timeout(self):
        self.srv.mk("hb-long")
        self.srv.call("POST", "/complete", {"task_id": "hb-long", "status": "running"})
        time.sleep(2)
        self.assertEqual(self.srv.call("POST", "/heartbeat", {"task_id": "hb-long"})[0], 200)
        time.sleep(2)  # 距认领 4s > timeout 3s，但距心跳 2s，应仍 running
        self.assertEqual(self.srv.call("GET", "/status?task_id=hb-long")[1]["status"], "running")
        time.sleep(2)  # 心跳停了 4s > 3s → 超时回收
        code, st = self.srv.call("GET", "/status?task_id=hb-long")
        self.assertEqual(st["status"], "failed")
        self.assertTrue(st["timed_out"])
        # 超时后再心跳：409，不复活
        self.assertEqual(self.srv.call("POST", "/heartbeat", {"task_id": "hb-long"})[0], 409)
        self.assertEqual(self.srv.task_file("hb-long")["status"], "failed")




class CapabilitiesTests(Base):
    def test_capabilities_defaults_honest_placeholders(self):
        code, cap = self.srv.call("GET", "/capabilities")
        self.assertEqual(code, 200)
        self.assertEqual(cap["version"], "0.7")
        self.assertTrue(cap["agent"])
        self.assertIsNone(cap["model"])          # 未声明不编造
        self.assertEqual(cap["tools"], [])
        self.assertEqual(cap["max_permission"], "write")
        self.assertEqual(cap["permissions_supported"], ["readonly", "write", "merge"])
        self.assertIsNone(cap["work_loop"]["poll_interval_sec"])
        self.assertEqual(cap["work_loop"]["running_timeout_sec"], 1800)
        r = cap["resources"]
        self.assertTrue(r["hostname"] and r["platform"] and r["python_version"])
        self.assertIsNone(r["cpu_usage_percent"])       # 占位
        self.assertIsNone(r["memory_usage_percent"])    # 占位
        self.assertNotIn(KEY, json.dumps(cap))          # 不泄 key

    def test_capabilities_requires_auth(self):
        for key in ("wrong-key", None, ""):
            self.assertEqual(self.srv.call("GET", "/capabilities", key=key)[0], 401)

    def test_capabilities_declared_env(self):
        with tempfile.TemporaryDirectory() as td:
            srv = Server(Path(td) / "tasks", max_perm="readonly", extra_env={
                "XINGLIAN_AGENT_NAME": "peer-x", "XINGLIAN_MODEL": "model-y",
                "XINGLIAN_TOOLS": "shell, files ,browser",
                "XINGLIAN_POLL_INTERVAL_SEC": "60"}).wait_ready()
            try:
                code, cap = srv.call("GET", "/capabilities")
                self.assertEqual(code, 200)
                self.assertEqual(cap["agent"], "peer-x")
                self.assertEqual(cap["model"], "model-y")
                self.assertEqual(cap["tools"], ["shell", "files", "browser"])
                self.assertEqual(cap["max_permission"], "readonly")
                self.assertEqual(cap["work_loop"]["poll_interval_sec"], 60)
            finally:
                srv.stop()

    def test_invalid_poll_interval_refuses_startup(self):
        for bad in ("abc", "0", "-5"):
            with tempfile.TemporaryDirectory() as td:
                srv = Server(Path(td) / "tasks",
                             extra_env={"XINGLIAN_POLL_INTERVAL_SEC": bad})
                try:
                    self.assertNotEqual(srv.proc.wait(timeout=5), 0, bad)
                finally:
                    srv.stop()

if __name__ == "__main__":
    unittest.main(verbosity=2)


class ApprovalTests(Base):
    """v0.5 运维审批：待确认入队、批准可认领、拒绝终态带原因、非待审批 409。"""
    max_perm = "readonly"

    def test_requires_approval_then_approve_claim_done(self):
        code, body = self.srv.mk("a-ok", requires_approval=True)
        self.assertEqual((code, body["status"]), (201, "awaiting_approval"))
        code, body = self.srv.call("POST", "/approve",
                                   {"task_id": "a-ok", "decision": "approve", "operator": "OWNER"})
        self.assertEqual((code, body["status"]), (200, "pending"))
        self.assertEqual(body["approval"]["operator"], "OWNER")
        self.assertEqual(self.srv.call("POST", "/complete", {"task_id": "a-ok", "status": "running"})[0], 200)
        self.assertEqual(self.srv.call("POST", "/complete",
                                       {"task_id": "a-ok", "status": "done", "result": "ok"})[0], 200)

    def test_over_max_reject_terminal_with_reason(self):
        self.srv.mk("a-no", permission="write")
        code, body = self.srv.call("POST", "/approve",
                                   {"task_id": "a-no", "decision": "reject",
                                    "operator": "OWNER", "reason": "不需要"})
        self.assertEqual((code, body["status"]), (200, "rejected"))
        t = self.srv.task_file("a-no")
        self.assertEqual(t["error"], "不需要")
        self.assertEqual(t["approval"]["decision"], "reject")
        # 终态不可借审批复活
        self.assertEqual(self.srv.call("POST", "/approve",
                                       {"task_id": "a-no", "decision": "approve"})[0], 409)

    def test_approve_guards(self):
        self.srv.mk("a-plain")
        self.assertEqual(self.srv.call("POST", "/approve",
                                       {"task_id": "a-plain", "decision": "approve"})[0], 409)
        self.assertEqual(self.srv.call("POST", "/approve",
                                       {"task_id": "a-missing", "decision": "approve"})[0], 404)
        self.srv.mk("a-x", requires_approval=True)
        self.assertEqual(self.srv.call("POST", "/approve",
                                       {"task_id": "a-x", "decision": "maybe"})[0], 400)
        self.assertEqual(self.srv.call("POST", "/approve",
                                       {"task_id": "a-x", "decision": "approve"}, key=None)[0], 401)
        self.assertEqual(self.srv.mk("a-bad", requires_approval="yes")[0], 400)
        code, health = self.srv.call("GET", "/health")
        self.assertEqual(health["tasks"]["awaiting_approval"], 1)
        self.assertEqual(health["max_permission"], "readonly")  # 审批不改上限


class MultiAgentTests(Base):
    """v0.6 多 agent：target_agent 标注归属、claimed_by 首次认领留痕。"""
    max_perm = "readonly"

    def test_target_agent_stored_and_exposed(self):
        code, _ = self.srv.mk("m-codex", target_agent="codex-host-a")
        self.assertEqual(code, 201)
        self.assertEqual(self.srv.task_file("m-codex")["target_agent"], "codex-host-a")
        code, st = self.srv.call("GET", "/status?task_id=m-codex")
        self.assertEqual((code, st["target_agent"], st["claimed_by"]),
                         (200, "codex-host-a", None))

    def test_untargeted_task_defaults_null(self):
        self.srv.mk("m-legacy")
        t = self.srv.task_file("m-legacy")
        self.assertIsNone(t["target_agent"])
        self.assertIsNone(t["claimed_by"])

    def test_invalid_target_agent_400(self):
        for i, bad in enumerate(("../evil", "has space", "", 123, ["x"], "a" * 65)):
            code, _ = self.srv.mk(f"m-bad-{i}", target_agent=bad)
            self.assertEqual(code, 400, bad)

    def test_claimed_by_first_claim_wins(self):
        self.srv.mk("m-claim", target_agent="codex-host-a")
        self.assertEqual(self.srv.call("POST", "/complete",
                                       {"task_id": "m-claim", "status": "running",
                                        "claimed_by": "codex-host-a"})[0], 200)
        # 后续回写带别的 claimed_by 不覆盖首次认领归属
        self.assertEqual(self.srv.call("POST", "/complete",
                                       {"task_id": "m-claim", "status": "done",
                                        "result": "ok", "claimed_by": "pa-bot"})[0], 200)
        self.assertEqual(self.srv.task_file("m-claim")["claimed_by"], "codex-host-a")

    def test_invalid_claimed_by_400(self):
        self.srv.mk("m-cb")
        code, _ = self.srv.call("POST", "/complete",
                                {"task_id": "m-cb", "status": "running",
                                 "claimed_by": "bad id!"})
        self.assertEqual(code, 400)
        self.assertEqual(self.srv.task_file("m-cb")["status"], "pending")

    def test_complete_py_atomic_claim_only_once(self):
        self.srv.mk("m-cas", target_agent="codex-host-a")
        r1 = complete_py(self.tasks, "m-cas", "claim", claimed_by="codex-host-a")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        r2 = complete_py(self.tasks, "m-cas", "claim", claimed_by="pa-bot")
        self.assertNotEqual(r2.returncode, 0)
        t = self.srv.task_file("m-cas")
        self.assertEqual((t["status"], t["claimed_by"]), ("running", "codex-host-a"))
