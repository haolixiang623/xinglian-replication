#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""星链 2 号机工程师 wrapper（claude/codex 共用，host python3.6 兼容）。

每位 agent 一个 systemd 服务，env 区分 AGENT_ID/AGENT_KIND/AGENT_MODEL/
AGENT_DIR。30 秒轮询驿站 127.0.0.1:18765，只认领标给自己的任务；
执行在 Docker 容器 xinglian-agent 里（--network host 直连本机中转
127.0.0.1:7863 与驿站），home/work 目录挂载隔离，中转 key 只从
AGENT_DIR/env（600）读入容器 env，不打印、不落日志。
权限上限 merge：readonly 只读模式，write/merge 全自主；
合并须 checks 全绿（Actions 额度未启动可本地证据豁免留痕）；
花钱/对外联系/签约须 OWNER 确认。结果截断 12000，超时 1500 秒。
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

AGENT_ID = os.environ["AGENT_ID"]
KIND = os.environ["AGENT_KIND"]  # claude | codex
MODEL = os.environ["AGENT_MODEL"]
AGENT_DIR = os.environ.get("AGENT_DIR", "/opt/xinglian-agents/" + AGENT_ID)
HOME_DIR = os.path.join(AGENT_DIR, "home")
WORK_DIR = os.path.join(AGENT_DIR, "work")
LOG_FILE = os.path.join(AGENT_DIR, "agent.log")
LOCK_FILE = os.path.join(AGENT_DIR, "agent.lock")
API_URL = os.environ.get("XINGLIAN_API_URL", "http://127.0.0.1:18765").rstrip("/")
KEY_FILE = os.environ.get("XINGLIAN_KEY_FILE", "/opt/xinglian-agents/.xinglian-key")
IMAGE = os.environ.get("AGENT_IMAGE", "xinglian-agent:latest")
BASE_URL = os.environ.get("AGENT_BASE_URL", "http://127.0.0.1:7863")
SMALL_MODEL = os.environ.get("AGENT_SMALL_MODEL", MODEL)
POLL_SEC = 30
EXEC_TIMEOUT_SEC = 1500
MAX_RESULT_CHARS = 12000
URL_RE = re.compile(r"https?://\S+")


def log(msg):
    line = "%s %s" % (time.strftime("%Y-%m-%dT%H:%M:%S%z"), msg)
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _api_key():
    with open(KEY_FILE, encoding="utf-8-sig") as f:
        return f.read().strip()


def _relay_key():
    with open(os.path.join(AGENT_DIR, "env"), encoding="utf-8") as f:
        for line in f:
            if line.startswith("RELAY_KEY="):
                return line.split("=", 1)[1].strip()
    raise RuntimeError("RELAY_KEY missing in agent env file")


class ApiUnavailable(Exception):
    pass


def api_request(method, path, body=None):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    last = None
    for attempt in range(4):
        try:
            req = urllib.request.Request(API_URL + path, data=data, method=method)
            req.add_header("X-Xinglian-Key", _api_key())
            req.add_header("Accept", "application/json")
            if data is not None:
                req.add_header("Content-Type", "application/json; charset=utf-8")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=15) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return resp.status, (json.loads(raw) if raw.strip() else {})
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                payload = json.loads(raw) if raw.strip() else {}
            except ValueError:
                payload = {"error": raw[:200]}
            if e.code < 500:
                return e.code, payload
            last = "http %s" % e.code
        except Exception as e:
            last = "%s: %s" % (type(e).__name__, getattr(e, "reason", e))
        if attempt < 3:
            time.sleep(min(2 ** attempt, 8))
    raise ApiUnavailable(URL_RE.sub("<url>", "%s %s unavailable: %s" % (method, path.split("?")[0], last))[:200])


def _task_status(task_id):
    code, payload = api_request("GET", "/status?task_id=" + urllib.parse.quote(task_id))
    return code, payload if isinstance(payload, dict) else {}


def _claim(task_id):
    body = {"task_id": task_id, "status": "running", "claimed_by": AGENT_ID,
            "progress": "host-b wrapper claimed"}
    try:
        code, payload = api_request("POST", "/complete", body)
    except ApiUnavailable as e:
        log("claim %s: %s; checking status" % (task_id, e))
        try:
            sc, st = _task_status(task_id)
        except ApiUnavailable:
            return False
        return sc == 200 and st.get("status") == "running" and st.get("claimed_by") == AGENT_ID
    if code != 200:
        log("claim %s failed http %s" % (task_id, code))
        return False
    for _ in range(3):
        try:
            sc, st = _task_status(task_id)
        except ApiUnavailable:
            time.sleep(2)
            continue
        if sc != 200:
            return False
        if st.get("status") != "running" or st.get("claimed_by") != AGENT_ID:
            log("claim %s lost status=%s claimed_by=%s" % (task_id, st.get("status"), st.get("claimed_by")))
            return False
        return True
    return False


def complete(task_id, status, text=None):
    if status == "claim":
        return _claim(task_id)
    if status == "heartbeat":
        body = {"task_id": task_id, "progress": str(text or "")}
        path = "/heartbeat"
    else:
        body = {"task_id": task_id, "status": status, "claimed_by": AGENT_ID}
        if text is not None:
            body["result" if status == "done" else "error"] = str(text)
        path = "/complete"
    try:
        code, _ = api_request("POST", path, body)
    except ApiUnavailable as e:
        log("complete %s %s failed: %s" % (task_id, status, e))
        return False
    return code == 200


def load_tasks():
    q = urllib.parse.urlencode({"target_agent": AGENT_ID, "status": "pending"})
    code, payload = api_request("GET", "/tasks?" + q)
    if code != 200 or not isinstance(payload, dict):
        raise ApiUnavailable("GET /tasks http %s" % code)
    tasks = [t for t in (payload.get("tasks") or []) if isinstance(t, dict)]
    return sorted(tasks, key=lambda t: t.get("created_at") or "")


def build_prompt(task):
    perm = task.get("permission") or "readonly"
    head = (
        "你是星链网络中的工程师 agent（2 号机 %s，模型 %s，权限 %s，全自主含合并）。"
        "在当前工作目录内完成任务；合并 PR 前必须确认 checks 全绿"
        "（GitHub Actions 因账单/额度 job 未启动、非代码红时，以本地门禁证据合并并在 PR 留痕明示豁免；代码真红不合）；"
        "花钱/对外联系/签约必须先停下等 OWNER 确认。结果直接作为最终回复输出，简洁、带依据，列改动文件与验证结果。"
        % (AGENT_ID, MODEL, perm))
    if perm == "readonly":
        head += "本任务为 readonly：只读不写，禁止修改/新建/删除任何文件，禁止 git commit/push 与任何对外动作；核不到就如实说未核到。"
    parts = [head + "\n最终回复末尾固定附三行（空写「无」，不省略）：\n"
             "decisions: <你做的关键决定>\nassumptions: <你的关键假设>\nskipped: <你跳过/未做的事>",
             "\n任务标题：%s" % task.get("title", ""),
             "\n任务指令：\n%s" % task.get("instruction", "")]
    if task.get("context"):
        parts.append("\n上下文：\n%s" % task["context"])
    return "\n".join(parts)


def docker_cmd(task):
    perm = task.get("permission") or "readonly"
    key = _relay_key()
    base = ["docker", "run", "--rm", "-i", "--network", "host",
            "--user", "1000:1000",
            "--memory", "1536m", "--memory-swap", "1536m",
            "--cpus", "1.5", "--pids-limit", "512",
            "-v", HOME_DIR + ":/home/agent",
            "-v", os.path.join(HOME_DIR, ".ssh") + ":/home/agent/.ssh:ro",
            "-v", WORK_DIR + ":/work", "-w", "/work",
            "-e", "HOME=/home/agent"]
    if KIND == "claude":
        mode = "plan" if perm == "readonly" else "bypassPermissions"
        cmd = base + [
            "-e", "ANTHROPIC_BASE_URL=" + BASE_URL,
            "-e", "ANTHROPIC_AUTH_TOKEN=" + key,
            "-e", "ANTHROPIC_MODEL=" + MODEL,
            "-e", "ANTHROPIC_SMALL_FAST_MODEL=" + SMALL_MODEL,
            "-e", "CLAUDE_CONFIG_DIR=/home/agent/.claude",
            IMAGE, "claude", "-p", "--output-format", "json",
            "--no-session-persistence", "--permission-mode", mode,
            "--model", MODEL]
        if perm == "readonly":
            cmd += ["--tools", "Read,Grep,Glob"]
        cmd += ["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
        return cmd
    # 2 号机 user.max_user_namespaces=0，codex 自带 bwrap 沙箱起不来（readonly 实测全挂），
    # 故 codex 恒 danger-full-access；readonly 靠提示词约束+事后审计，与现有六位 full-access 口径一致。
    sandbox = "danger-full-access"
    return base + [
        "-e", "CODEX_HOME=/home/agent/.codex",
        "-e", "RELAY_KEY=" + key,
        IMAGE, "codex", "exec", "--sandbox", sandbox,
        "--skip-git-repo-check", "--ephemeral", "--color", "never",
        "-c", 'approval_policy="never"', "-C", "/work",
        "-o", "/work/.last-result.txt", "-"]



# --- 活动心跳（2026-12-29 盲区三招）：心跳 progress 带 act: 摘要，
# guard 据最近输出/最近文件改动判「还在干活」等跑完，不误改派。
# 格式 act:out_lines=N out_bytes=N out_age=秒(-1=尚无输出) files=N files_age=秒(-1=无改动)
class _Activity:
    def __init__(self, cwd):
        self.cwd = str(cwd)
        self.started = time.time()
        self.out_lines = 0
        self.out_bytes = 0
        self.last_out_at = None
        self._lock = threading.Lock()

    def feed(self, chunk):
        if not chunk:
            return
        with self._lock:
            self.out_bytes += len(chunk)
            self.out_lines += chunk.count(b"\n")
            self.last_out_at = time.time()

    def _changed_files(self):
        n, newest, seen = 0, None, 0
        for root, dirs, files in os.walk(self.cwd):
            dirs[:] = [d for d in dirs if d not in
                       (".git", "node_modules", "__pycache__", ".venv", "venv")]
            for fn in files:
                seen += 1
                if seen > 20000:
                    return n, newest
                try:
                    mt = os.path.getmtime(os.path.join(root, fn))
                except OSError:
                    continue
                if mt >= self.started - 2:
                    n += 1
                    newest = mt if newest is None else max(newest, mt)
        return n, newest

    def summary(self):
        now = time.time()
        with self._lock:
            lines, nbytes, last = self.out_lines, self.out_bytes, self.last_out_at
        try:
            files, newest = self._changed_files()
        except Exception:
            files, newest = 0, None
        out_age = int(now - last) if last else -1
        files_age = int(now - newest) if newest else -1
        return (f"act:out_lines={lines} out_bytes={nbytes} out_age={out_age} "
                f"files={files} files_age={files_age}")


def _tracked_communicate(proc, activity, input_bytes=None, timeout=None):
    """替代 proc.communicate：边读边记输出活动，超时抛 TimeoutExpired。"""
    bufs = {proc.stdout: [], proc.stderr: []}

    def reader(stream):
        try:
            while True:
                chunk = stream.read1(65536) if hasattr(stream, "read1") else stream.read(65536)
                if not chunk:
                    break
                activity.feed(chunk)
                bufs[stream].append(chunk)
        except Exception:
            pass

    threads = [threading.Thread(target=reader, args=(s,), daemon=True)
               for s in bufs if s is not None]
    for t in threads:
        t.start()
    if input_bytes is not None and proc.stdin is not None:
        try:
            proc.stdin.write(input_bytes)
            proc.stdin.close()
        except Exception:
            pass
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        raise
    for t in threads:
        t.join(timeout=5)
    return b"".join(bufs[proc.stdout]), b"".join(bufs[proc.stderr])


def run_once(task, prompt, activity=None):
    started = time.time()
    proc = subprocess.Popen(docker_cmd(task), stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out_b, err_b = _tracked_communicate(
            proc, activity or _Activity(WORK_DIR),
            input_bytes=prompt.encode("utf-8"), timeout=EXEC_TIMEOUT_SEC)
        exit_code = proc.returncode
    except subprocess.TimeoutExpired:
        proc.kill()
        return None, "%s timeout after %ss" % (KIND, EXEC_TIMEOUT_SEC), False
    duration = int(time.time() - started)
    out = out_b.decode("utf-8", errors="replace").strip()
    err = err_b.decode("utf-8", errors="replace").strip()
    if KIND == "claude":
        try:
            payload = json.loads(out)
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            result = str(payload.get("result") or "").strip()
            meta = "subtype=%s stop_reason=%s num_turns=%s" % (
                payload.get("subtype"), payload.get("stop_reason"), payload.get("num_turns"))
            if exit_code == 0 and not payload.get("is_error") and result:
                log("task %s done in %ss result %s chars" % (task["task_id"], duration, len(result)))
                return result[:MAX_RESULT_CHARS], None, False
            if exit_code == 0 and not payload.get("is_error") and not result:
                return None, "claude exit=0 empty_result duration=%ss (%s)" % (duration, meta), True
            tail = URL_RE.sub("<url>", (result or err)[-1500:])
            return None, "claude exit=%s is_error=%s duration=%ss %s\n%s" % (
                exit_code, payload.get("is_error"), duration, meta, tail), False
        tail = URL_RE.sub("<url>", (err or out)[-1500:])
        return None, "claude exit=%s duration=%ss non-json\n%s" % (exit_code, duration, tail), False
    result_file = os.path.join(WORK_DIR, ".last-result.txt")
    result = ""
    if os.path.exists(result_file):
        with open(result_file, encoding="utf-8", errors="replace") as f:
            result = f.read().strip()
    if exit_code == 0 and result:
        log("task %s done in %ss result %s chars" % (task["task_id"], duration, len(result)))
        return result[:MAX_RESULT_CHARS], None, False
    tail = URL_RE.sub("<url>", "\n".join((err or out).splitlines()[-15:]))[:2000]
    return None, "codex exit=%s duration=%ss\n%s" % (exit_code, duration, tail), False


def run_task(task):
    started = time.time()
    stop_hb = threading.Event()
    activity = _Activity(WORK_DIR)

    def heartbeat():
        while not stop_hb.wait(60):
            complete(task["task_id"], "heartbeat",
                     "%s running %ss %s" % (KIND, int(time.time() - started),
                                            activity.summary()))

    hb = threading.Thread(target=heartbeat, daemon=True)
    hb.start()
    try:
        prompt = build_prompt(task)
        result, error, empty = run_once(task, prompt, activity)
        if empty and (task.get("permission") or "readonly") == "readonly":
            log("task %s empty result, retry once (readonly)" % task["task_id"])
            result2, error2, _ = run_once(
                task, prompt + "\n\n注意：上一轮未输出最终文本。本轮必须输出正文，末尾附 decisions/assumptions/skipped 三行。", activity)
            if result2 is not None:
                return result2, None
            return None, "%s; retry also failed: %s" % (error, error2)
        return result, error
    finally:
        stop_hb.set()


def image_ready():
    try:
        r = subprocess.run(["docker", "image", "inspect", IMAGE],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        return r.returncode == 0
    except Exception:
        return False


def process_one():
    tasks = load_tasks()
    task = None
    for t in tasks:
        if t.get("status") == "pending" and t.get("target_agent") == AGENT_ID:
            task = t
            break
    if task is None:
        return False
    if not image_ready():
        log("WARN image %s not ready; task left pending" % IMAGE)
        return True
    task_id = task["task_id"]
    if not complete(task_id, "claim"):
        log("task %s claim failed, skip" % task_id)
        return True
    log("task %s claimed: %s" % (task_id, str(task.get("title", ""))[:80]))
    try:
        permission = task.get("permission")
        if permission not in ("readonly", "write", "merge"):
            complete(task_id, "rejected",
                     "wrapper max_permission=merge, task permission=%s not executed" % permission)
            return True
        result, error = run_task(task)
        if result is not None:
            complete(task_id, "done", result)
        else:
            complete(task_id, "failed", error or "execution failed")
            log("task %s failed: %s" % (task_id, str(error)[:200]))
        return True
    except Exception as e:
        log("task %s exception after claim: %s" % (task_id, e))
        try:
            complete(task_id, "failed", "wrapper exception after claim (anti-orphan): %s: %s"
                     % (type(e).__name__, URL_RE.sub("<url>", str(e))[:300]))
        except Exception:
            pass
        return True


def acquire_single_instance():
    if os.path.exists(LOCK_FILE):
        try:
            with open(LOCK_FILE, encoding="utf-8") as f:
                pid = int(f.read().strip())
            if pid != os.getpid():
                os.kill(pid, 0)
                return False
        except (OSError, ValueError):
            pass
    with open(LOCK_FILE, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))
    return True


def main():
    for d in (HOME_DIR, WORK_DIR):
        if not os.path.isdir(d):
            os.makedirs(d)
    if not acquire_single_instance():
        log("another wrapper instance running, exit")
        return 0
    log("wrapper start agent=%s kind=%s model=%s poll=%ss image=%s max_permission=merge"
        % (AGENT_ID, KIND, MODEL, POLL_SEC, IMAGE))
    while True:
        try:
            process_one()
        except Exception as e:
            log("loop error: %s: %s" % (type(e).__name__, e))
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    sys.exit(main())
