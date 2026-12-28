#!/usr/bin/env python3
"""星链行动 · 最小 agent 服务模板（Python 标准库，零第三方依赖）v0.7

部署在 1 号机，只绑内网地址，经加密网（SSH 隧道/Tailscale）被 Muse 直连。
任务队列落文件：tasks/<task_id>.json，结果由本机 agent 处理后回写同一文件。

用法:
  set XINGLIAN_KEY=<共享密钥>          # Windows cmd
  $env:XINGLIAN_KEY="<共享密钥>"       # PowerShell
  python agent.py --host 127.0.0.1 --port 18765

环境变量:
  XINGLIAN_KEY                 必填，未设/空白拒绝启动（fail-closed）
  XINGLIAN_MAX_PERMISSION      readonly|write|merge，默认 readonly，非法值拒绝启动
  XINGLIAN_AGENT_NAME          本机 agent 名字，默认 agent-1
  XINGLIAN_RUNNING_TIMEOUT_SEC running 无心跳超时秒数，默认 1800，非法值拒绝启动
  XINGLIAN_TASKS_DIR           任务目录，默认 ./tasks（主要供测试隔离）
  XINGLIAN_MODEL               自报模型名（/capabilities），未设为 null，不编造
  XINGLIAN_TOOLS               自报工具能力，逗号分隔（如 shell,files,browser），未设为空列表
  XINGLIAN_POLL_INTERVAL_SEC   自报工作循环轮询间隔秒数，未设为 null，非法值拒绝启动

默认只绑 127.0.0.1：外部访问一律走 SSH 隧道转发，不暴露公网。
如需绑内网网卡地址，显式传 --host <内网IP>，切勿绑 0.0.0.0 到公网。

并发模型: 跨进程锁文件（tasks/.xinglian.lock）串行化所有
load-modify-save；写入用唯一 tmp 文件 + fsync + os.replace 原子替换。
complete.py 遵守同一把锁，因此 HTTP 回写与文件回写并发也不会丢更新。
"""
import argparse
import contextlib
import hmac
import json
import os
import platform
import re
import shutil
import socket
import secrets
import sys
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parent
TASKS_DIR = Path(os.environ.get("XINGLIAN_TASKS_DIR") or (ROOT / "tasks"))
TASKS_DIR.mkdir(parents=True, exist_ok=True)
LOCK_FILE = TASKS_DIR / ".xinglian.lock"

PERMISSIONS = ("readonly", "write", "merge")  # 只读 / 可写 / 可合并
STATUSES = ("awaiting_approval", "pending", "running", "done", "failed", "rejected")
TERMINAL = ("done", "failed", "rejected")
# 状态机: 终态不可变（改错了开新任务，不回写覆盖）；pending 可直接终结（快任务免认领）
TRANSITIONS = {
    "awaiting_approval": (),  # 只能经 POST /approve 由 OWNER 决定，/complete 认领不了
    "pending": ("running", "done", "failed", "rejected"),
    "running": ("running", "done", "failed", "rejected"),
    "done": (),
    "failed": (),
    "rejected": (),
}
TASK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
AGENT_ID_RE = TASK_ID_RE  # target_agent / claimed_by 与 task_id 同一字符集
LOCK_TIMEOUT_SEC = 5.0
LOCK_STALE_SEC = 30.0


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())


def parse_iso(s):
    """解析 now_iso() 格式（兼容带冒号时区），失败返回 None。"""
    if not isinstance(s, str) or not s:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z",):
        try:
            return datetime.strptime(s, fmt).timestamp()
        except ValueError:
            pass
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None


def running_timeout_sec() -> float:
    raw = os.environ.get("XINGLIAN_RUNNING_TIMEOUT_SEC", "1800")
    try:
        v = float(raw)
    except ValueError:
        raise SystemExit(f"拒绝启动：XINGLIAN_RUNNING_TIMEOUT_SEC 不是数字: {raw!r}")
    if v < 1:
        raise SystemExit("拒绝启动：XINGLIAN_RUNNING_TIMEOUT_SEC 必须 >= 1")
    return v


def max_permission() -> str:
    v = os.environ.get("XINGLIAN_MAX_PERMISSION", "readonly")
    if v not in PERMISSIONS:
        raise SystemExit(
            f"拒绝启动：XINGLIAN_MAX_PERMISSION 必须是 {PERMISSIONS} 之一，收到 {v!r}（fail-closed）")
    return v


def poll_interval_sec():
    """自报轮询间隔：未设返回 None（未声明）；设了必须是正数，否则拒绝启动。"""
    raw = os.environ.get("XINGLIAN_POLL_INTERVAL_SEC")
    if raw is None or not raw.strip():
        return None
    try:
        v = float(raw)
    except ValueError:
        raise SystemExit(f"拒绝启动：XINGLIAN_POLL_INTERVAL_SEC 不是数字: {raw!r}")
    if v <= 0:
        raise SystemExit("拒绝启动：XINGLIAN_POLL_INTERVAL_SEC 必须 > 0")
    return v


def declared_tools() -> list:
    raw = os.environ.get("XINGLIAN_TOOLS", "")
    tools = [t.strip()[:64] for t in raw.split(",") if t.strip()]
    return tools[:50]


def capabilities() -> dict:
    """agent 自报能力清单。未声明字段如实为 null/空列表，绝不编造模型与工具；
    资源状态给标准库可得的基础项，CPU/内存占用率无第三方库不采集，占位 null。"""
    model = (os.environ.get("XINGLIAN_MODEL") or "").strip()[:128] or None
    try:
        disk = shutil.disk_usage(TASKS_DIR)
        disk_free = disk.free
    except OSError:
        disk_free = None
    return {
        "ok": True, "version": "0.7",
        "agent": os.environ.get("XINGLIAN_AGENT_NAME", "agent-1"),
        "model": model,
        "tools": declared_tools(),
        "max_permission": max_permission(),
        "permissions_supported": list(PERMISSIONS),
        "work_loop": {
            "poll_interval_sec": poll_interval_sec(),
            "running_timeout_sec": running_timeout_sec(),
            "heartbeat_interval_sec_recommended_max": running_timeout_sec() / 3,
        },
        "resources": {
            "hostname": socket.gethostname(),
            "platform": platform.system(),
            "platform_release": platform.release(),
            "python_version": platform.python_version(),
            "cpu_count": os.cpu_count(),
            "cpu_usage_percent": None,      # 占位：标准库不采集
            "memory_usage_percent": None,   # 占位：标准库不采集
            "tasks_dir_disk_free_bytes": disk_free,
        },
        "declared_via": "environment",  # 自报口径，非服务端核实
        "time": now_iso(),
    }


@contextlib.contextmanager
def queue_lock():
    """跨进程锁文件（O_EXCL 抢占，跨线程同样有效，故不再叠线程锁——
    叠了会形成 convoy：持线程锁者自旋等锁文件时堵住所有其他请求）。
    超 LOCK_STALE_SEC 视为持锁进程已崩溃，破锁重试。临界区只做文件读写，毫秒级。"""
    deadline = time.time() + LOCK_TIMEOUT_SEC
    fd = None
    while True:
        try:
            fd = os.open(LOCK_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()} {time.time():.0f}".encode())
            break
        except FileExistsError:
            try:
                age = time.time() - LOCK_FILE.stat().st_mtime
            except OSError:
                age = 0
            if age > LOCK_STALE_SEC:
                with contextlib.suppress(OSError):
                    LOCK_FILE.unlink()
                continue
            if time.time() > deadline:
                raise TimeoutError("task queue lock busy")
            time.sleep(0.002 + secrets.randbelow(8) / 1000)
    try:
        yield
    finally:
        os.close(fd)
        with contextlib.suppress(OSError):
            LOCK_FILE.unlink()


def task_path(task_id: str) -> Path:
    if not isinstance(task_id, str) or not TASK_ID_RE.match(task_id):
        raise ValueError("invalid task_id (allowed: [A-Za-z0-9_-]{1,64})")
    return TASKS_DIR / f"{task_id}.json"


def load_task_locked(task_id: str):
    """调用方须持有 queue_lock。文件损坏抛 json.JSONDecodeError。"""
    p = task_path(task_id)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def save_task_locked(task: dict):
    """调用方须持有 queue_lock。唯一 tmp + fsync + 原子替换。"""
    p = task_path(task["task_id"])
    tmp = TASKS_DIR / f".{task['task_id']}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(task, ensure_ascii=False, indent=2))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()
    # 目录 fsync 保证 rename 落盘（Windows 不支持，忽略）
    with contextlib.suppress(OSError):
        dfd = os.open(TASKS_DIR, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)


def last_heartbeat_epoch(task: dict):
    """心跳基准：heartbeat_at，旧任务回退 claimed_at / updated_at。"""
    for k in ("heartbeat_at", "claimed_at", "updated_at"):
        ts = parse_iso(task.get(k))
        if ts is not None:
            return ts
    return None


def mark_stale_locked(task: dict, timeout: float) -> bool:
    """running 且无心跳超 timeout → failed（不自动重排，避免非幂等任务重复执行）。
    返回是否发生了迁移。调用方须持有 queue_lock。"""
    if task.get("status") != "running":
        return False
    hb = last_heartbeat_epoch(task)
    if hb is None:
        return False  # 时间字段全坏：不凭空判死，留给人工看
    if time.time() - hb <= timeout:
        return False
    task["status"] = "failed"
    task["timed_out"] = True
    task["error"] = (
        f"stale_running_timeout: no heartbeat for >{timeout:.0f}s "
        f"(last heartbeat {task.get('heartbeat_at') or task.get('updated_at')}); "
        "marked failed by server, not auto-requeued to avoid duplicate execution")
    task["updated_at"] = now_iso()
    save_task_locked(task)
    return True


def sweep_stale() -> dict:
    """全队列扫描：回收 stale running，统计各状态与损坏文件数。"""
    timeout = running_timeout_sec()
    counts = {s: 0 for s in STATUSES}
    counts["corrupt"] = 0
    counts["timed_out_now"] = 0
    with queue_lock():
        for p in sorted(TASKS_DIR.glob("*.json")):
            try:
                task = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                counts["corrupt"] += 1
                print(f"[{now_iso()}] WARN corrupt task file skipped: {p.name}")
                continue
            if mark_stale_locked(task, timeout):
                counts["timed_out_now"] += 1
            st = task.get("status")
            if st in counts:
                counts[st] += 1
    return counts


SUMMARY_TASK_FIELDS = ("task_id", "title", "status", "from", "permission",
                       "created_at", "updated_at", "claimed_at", "heartbeat_at",
                       "progress", "timed_out", "approval_reason", "target_agent",
                       "claimed_by", "approval", "evidence_type")


def summarize_task(task: dict) -> dict:
    """GET /tasks?fields=summary 的裁剪视图：去掉 instruction/context/result
    全文（及 workdir 等未列字段），error 截 300 字，result 只留首个非空行
    空白折叠后截 120 字的 result_excerpt（无结果为空串）。只读变换，不改存储。"""
    rec = {k: task.get(k) for k in SUMMARY_TASK_FIELDS}
    error = task.get("error")
    rec["error"] = str(error)[:300] if error else error
    excerpt = ""
    result = task.get("result")
    if result:
        text = result if isinstance(result, str) else str(result)
        for line in text.splitlines():
            line = " ".join(line.split())
            if line:
                excerpt = line[:120]
                break
    rec["result_excerpt"] = excerpt
    return rec


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128  # 默认 backlog=5，并发连接溢出会丢 SYN 导致客户端秒级重传
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    server_version = "XinglianAgent/0.7"

    # ---- 基础 ----
    def log_message(self, fmt, *args):  # 只打一行简日志，不打 key/正文；写不进就丢，绝不堵请求
        with contextlib.suppress(OSError):
            print(f"[{now_iso()}] {self.command} {self.path} {args[1] if len(args) > 1 else ''}",
                  flush=True)

    def send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def authed(self) -> bool:
        expected = os.environ.get("XINGLIAN_KEY", "")
        if not expected.strip():
            return False  # 未设 key 一律拒绝，fail-closed
        given = self.headers.get("X-Xinglian-Key", "")
        return hmac.compare_digest(given, expected)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 1_000_000:
            raise ValueError("bad content length")
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(body, dict):
            raise ValueError("request body must be a JSON object")
        return body

    # ---- 路由 ----
    def do_GET(self):
        if not self.authed():
            return self.send_json(401, {"error": "unauthorized"})
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            if u.path == "/health":
                counts = sweep_stale()
                return self.send_json(200, {
                    "ok": True, "version": "0.7",
                    "agent": os.environ.get("XINGLIAN_AGENT_NAME", "agent-1"),
                    "max_permission": max_permission(),
                    "running_timeout_sec": running_timeout_sec(),
                    "tasks": counts, "time": now_iso()})
            if u.path == "/capabilities":
                return self.send_json(200, capabilities())
            if u.path in ("/status", "/result"):
                task_id = (q.get("task_id") or [""])[0]
                with queue_lock():
                    task = load_task_locked(task_id)
                    if task is not None:
                        mark_stale_locked(task, running_timeout_sec())
                if task is None:
                    return self.send_json(404, {"error": "task not found", "task_id": task_id})
                if u.path == "/status":
                    # v0.5 §12：heartbeat_at=null 时 heartbeat_age_sec=null（内部超时
                    # 回退基准不外露）；另加 queue_age_sec（距 created_at）。
                    hb = parse_iso(task.get("heartbeat_at"))
                    created = parse_iso(task.get("created_at"))
                    now = time.time()
                    return self.send_json(200, {
                        **{k: task.get(k) for k in
                           ("task_id", "status", "from", "permission", "created_at",
                            "updated_at", "claimed_at", "heartbeat_at", "progress",
                            "approval_reason", "approval", "target_agent",
                            "claimed_by", "workdir")},
                        "heartbeat_age_sec": (round(now - hb, 1) if hb else None),
                        "queue_age_sec": (round(now - created, 1) if created else None),
                        "timed_out": bool(task.get("timed_out"))})
                # /result：未完成返回 202 + 当前状态，完成返回结果
                if task["status"] not in TERMINAL:
                    return self.send_json(202, {"task_id": task_id, "status": task["status"],
                                                "heartbeat_at": task.get("heartbeat_at"),
                                                "progress": task.get("progress")})
                return self.send_json(200, {"task_id": task_id, "status": task["status"],
                                            "result": task.get("result"), "error": task.get("error"),
                                            "timed_out": bool(task.get("timed_out")),
                                            "updated_at": task.get("updated_at")})
            if u.path == "/tasks":
                return self.list_tasks(q)
            return self.send_json(404, {"error": "not found"})
        except ValueError as e:  # 含 JSONDecodeError 与 invalid task_id
            return self.send_json(400, {"error": str(e)})
        except TimeoutError:
            return self.send_json(503, {"error": "task queue busy, retry"})
        except OSError as e:
            return self.send_json(500, {"error": f"io error: {e}"})

    def list_tasks(self, q):
        """只读列出任务（v0.8，供远端执行器经 HTTP 轮询）。不回收 stale、不写任何文件。
        可选过滤：target_agent、status（均为精确匹配）。按 created_at、文件名升序排序；损坏文件跳过并计数。
        可选 limit=N：只返回最新 N 条（升序的尾部，响应内仍升序；非法值忽略不报错）；
        可选 fields=summary：裁掉 instruction/context/result 全文，见 summarize_task。
        不带新参数时响应与旧版完全一致。"""
        f_target = (q.get("target_agent") or [""])[0].strip() or None
        f_status = (q.get("status") or [""])[0].strip() or None
        if f_target is not None and not AGENT_ID_RE.match(f_target):
            return self.send_json(400, {"error": "invalid target_agent"})
        if f_status is not None and f_status not in STATUSES:
            return self.send_json(400, {"error": "invalid status", "allowed": list(STATUSES)})
        items = []
        corrupt = 0
        with queue_lock():
            for p in sorted(TASKS_DIR.glob("*.json")):
                try:
                    task = json.loads(p.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    corrupt += 1
                    continue
                if not isinstance(task, dict):
                    corrupt += 1
                    continue
                if f_target is not None and task.get("target_agent") != f_target:
                    continue
                if f_status is not None and task.get("status") != f_status:
                    continue
                items.append((str(task.get("created_at") or ""), p.name, task))
        items.sort(key=lambda x: (x[0], x[1]))
        tasks = [x[2] for x in items]
        # limit：非法值（非整数/<=0）忽略不报错。现有排序为升序，
        # 取尾部即最新 N 条（大盘要最新 200；取头部会拿到最旧任务）。
        raw_limit = (q.get("limit") or [""])[0].strip()
        if raw_limit:
            try:
                limit = int(raw_limit)
            except ValueError:
                limit = 0
            if limit > 0:
                tasks = tasks[-limit:]
        if (q.get("fields") or [""])[0].strip() == "summary":
            tasks = [summarize_task(t) for t in tasks]
        return self.send_json(200, {"ok": True, "count": len(tasks), "corrupt": corrupt,
                                    "filter": {"target_agent": f_target, "status": f_status},
                                    "tasks": tasks, "time": now_iso()})

    def do_POST(self):
        if not self.authed():
            return self.send_json(401, {"error": "unauthorized"})
        u = urlparse(self.path)
        try:
            body = self.read_json()
            if u.path == "/task":
                return self.create_task(body)
            if u.path == "/complete":
                return self.complete_task(body)
            if u.path == "/heartbeat":
                return self.heartbeat(body)
            if u.path == "/approve":
                return self.approve_task(body)
            return self.send_json(404, {"error": "not found"})
        except ValueError as e:
            return self.send_json(400, {"error": str(e)})
        except TimeoutError:
            return self.send_json(503, {"error": "task queue busy, retry"})
        except OSError as e:
            return self.send_json(500, {"error": f"io error: {e}"})

    @staticmethod
    def _req_str(body, field, required=True):
        v = body.get(field)
        if v is None:
            if required:
                raise ValueError(f"{field} required")
            return ""
        if not isinstance(v, str):
            raise ValueError(f"{field} must be a string")
        if required and not v.strip():
            raise ValueError(f"{field} required")
        return v.strip() if field != "instruction" else v

    def create_task(self, body):
        sender = self._req_str(body, "from")
        title = self._req_str(body, "title")
        instruction = self._req_str(body, "instruction")
        context = self._req_str(body, "context", required=False)
        permission = body.get("permission") or "readonly"
        if not isinstance(permission, str) or permission not in PERMISSIONS:
            return self.send_json(400, {"error": f"permission must be one of {PERMISSIONS}"})
        # v0.6 多 agent：target_agent 可选，标注任务归哪个 agent 认领。
        # 未标注 = 旧口径（任一本机 agent 可认领）；wrapper 类 agent 只认领
        # 明确标给自己的任务，避免抢走其他 agent 的任务（如 PA Bot 验证任务）。
        target_agent = body.get("target_agent")
        if target_agent is not None and (
                not isinstance(target_agent, str)
                or not AGENT_ID_RE.match(target_agent)):
            return self.send_json(400, {"error": "invalid target_agent"})
        # 本机允许的最高权限（OWNER 在部署时定，默认只读，fail-closed）
        # 注意：只认环境变量，body 里任何 max_permission 之类字段一律忽略，发送方不能自升
        max_perm = max_permission()
        requires = body.get("requires_approval", False)
        if not isinstance(requires, bool):
            return self.send_json(400, {"error": "requires_approval must be a boolean"})
        # v0.5：超上限/显式待确认不再 403 丢弃，而是入队 awaiting_approval
        # 等 OWNER 在大盘逐条批准/拒绝；上限本身不变，批准只是单条放行，
        # 未批准前认领路径（/complete、complete.py）一律拒绝。
        approval_reason = None
        if PERMISSIONS.index(permission) > PERMISSIONS.index(max_perm):
            approval_reason = f"permission {permission} exceeds local max {max_perm}"
        elif requires:
            approval_reason = "requires_approval"
        # v0.7：workdir 可选，write 任务的工作目录（本机绝对路径）。
        # 只校验形态不校验存在性，认领方执行前再核；未标注则用任务专属目录。
        workdir = body.get("workdir")
        if workdir is not None and (
                not isinstance(workdir, str) or len(workdir) > 260
                or not re.match(r"^[A-Za-z]:\\[^\x00-\x1f]*$", workdir)):
            return self.send_json(400, {"error": "invalid workdir (absolute Windows path)"})
        task_id = body.get("task_id") or f"t-{time.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(4)}"
        if not isinstance(task_id, str) or not TASK_ID_RE.match(task_id):
            return self.send_json(400, {"error": "invalid task_id (allowed: [A-Za-z0-9_-]{1,64})"})
        task = {
            "task_id": task_id,
            "from": sender,
            "title": title,
            "instruction": instruction,
            "context": context,
            "permission": permission,
            "status": "awaiting_approval" if approval_reason else "pending",
            "approval_reason": approval_reason, "approval": None,
            "result": None, "error": None, "progress": None,
            "target_agent": target_agent, "claimed_by": None,
            "evidence_type": body.get("evidence_type") if isinstance(body.get("evidence_type"), str) else None,
            "workdir": workdir,
            "claimed_at": None, "heartbeat_at": None, "timed_out": False,
            "created_at": now_iso(),
            "updated_at": now_iso(),
        }
        with queue_lock():  # 查重+创建在同一临界区，并发同 id 只有一个 201
            if load_task_locked(task_id) is not None:
                return self.send_json(409, {"error": "task_id already exists", "task_id": task_id})
            save_task_locked(task)
        return self.send_json(201, {"task_id": task_id, "status": task["status"],
                                    "approval_reason": approval_reason})

    def complete_task(self, body):
        """本机 agent 处理完后回写结果（也可用 complete.py 直接改文件，二选一）。
        只允许改 status/result/error/progress，permission 等字段不可经此修改。"""
        task_id = body.get("task_id") or ""
        status = body.get("status") or ""
        if status not in ("running", "done", "failed", "rejected"):
            return self.send_json(400, {"error": "status must be running/done/failed/rejected"})
        for f in ("result", "error", "progress"):
            if f in body and body[f] is not None and not isinstance(body[f], str):
                return self.send_json(400, {"error": f"{f} must be a string"})
        claimed_by = body.get("claimed_by")
        if claimed_by is not None and (
                not isinstance(claimed_by, str)
                or not AGENT_ID_RE.match(claimed_by)):
            return self.send_json(400, {"error": "invalid claimed_by"})
        with queue_lock():
            task = load_task_locked(str(task_id))
            if task is None:
                return self.send_json(404, {"error": "task not found", "task_id": task_id})
            mark_stale_locked(task, running_timeout_sec())
            cur = task.get("status")
            if status not in TRANSITIONS.get(cur, ()):
                return self.send_json(409, {"error": f"illegal transition {cur} -> {status}",
                                            "task_id": task_id, "status": cur})
            task["status"] = status
            # v0.6：首次认领者留痕，后续回写不覆盖（审计归属以首次为准）
            if claimed_by and not task.get("claimed_by"):
                task["claimed_by"] = claimed_by
            if status == "running":
                if cur == "pending":
                    task["claimed_at"] = now_iso()
                task["heartbeat_at"] = now_iso()
            if "result" in body:
                task["result"] = body["result"]
            if "error" in body:
                task["error"] = body["error"]
            if "progress" in body and body["progress"] is not None:
                task["progress"] = body["progress"][:500]
            task["updated_at"] = now_iso()
            save_task_locked(task)
        return self.send_json(200, {"task_id": task_id, "status": status})

    def approve_task(self, body):
        """OWNER 逐条审批 awaiting_approval 任务（大盘经隧道调用，同一 key 鉴权）。
        approve -> pending（可认领；权限上限配置不变，只是本条放行）；
        reject -> rejected 终态并带原因。决定留痕进任务 approval 字段。
        非 awaiting_approval 一律 409，终态不可借审批复活。"""
        task_id = body.get("task_id") or ""
        decision = body.get("decision") or ""
        if decision not in ("approve", "reject"):
            return self.send_json(400, {"error": "decision must be approve/reject"})
        operator = body.get("operator") or "OWNER"
        reason = body.get("reason")
        if not isinstance(operator, str) or not operator.strip():
            return self.send_json(400, {"error": "operator must be a non-empty string"})
        if reason is not None and not isinstance(reason, str):
            return self.send_json(400, {"error": "reason must be a string"})
        reason = (reason or "").strip()[:500] or None
        with queue_lock():
            task = load_task_locked(str(task_id))
            if task is None:
                return self.send_json(404, {"error": "task not found", "task_id": task_id})
            if task.get("status") != "awaiting_approval":
                return self.send_json(409, {"error": f"not awaiting approval, current {task.get('status')}",
                                            "task_id": task_id, "status": task.get("status")})
            task["approval"] = {"decision": decision, "operator": operator.strip()[:64],
                                "reason": reason, "at": now_iso()}
            if decision == "approve":
                task["status"] = "pending"
            else:
                task["status"] = "rejected"
                task["error"] = reason or "rejected by OWNER via board"
            task["updated_at"] = now_iso()
            save_task_locked(task)
        return self.send_json(200, {"task_id": task_id, "status": task["status"],
                                    "approval": task["approval"]})

    def heartbeat(self, body):
        """长任务心跳：仅 running 可续命，更新 heartbeat_at 与可选 progress。
        建议间隔 <= running_timeout/3（默认 timeout 1800s，建议每 60~300s 一次）。"""
        task_id = body.get("task_id") or ""
        progress = body.get("progress")
        if progress is not None and not isinstance(progress, str):
            return self.send_json(400, {"error": "progress must be a string"})
        with queue_lock():
            task = load_task_locked(str(task_id))
            if task is None:
                return self.send_json(404, {"error": "task not found", "task_id": task_id})
            if mark_stale_locked(task, running_timeout_sec()):
                return self.send_json(409, {"error": "task already timed out and marked failed",
                                            "task_id": task_id, "status": "failed"})
            if task.get("status") != "running":
                return self.send_json(409, {"error": f"heartbeat requires running, current {task.get('status')}",
                                            "task_id": task_id, "status": task.get("status")})
            task["heartbeat_at"] = now_iso()
            if progress is not None:
                task["progress"] = progress[:500]
            task["updated_at"] = now_iso()
            save_task_locked(task)
        return self.send_json(200, {"task_id": task_id, "status": "running",
                                    "heartbeat_at": task["heartbeat_at"]})


def main():
    ap = argparse.ArgumentParser(description="星链行动最小 agent 服务")
    ap.add_argument("--host", default="127.0.0.1", help="绑定地址，默认仅本机（走隧道访问）")
    ap.add_argument("--port", type=int, default=18765)
    args = ap.parse_args()
    key = os.environ.get("XINGLIAN_KEY", "")
    if not key.strip():
        raise SystemExit("拒绝启动：未设置环境变量 XINGLIAN_KEY（fail-closed）")
    if len(key) < 16:
        print("WARN: XINGLIAN_KEY 长度 < 16，建议换更长的随机串", file=sys.stderr)
    max_permission()        # 非法权限上限拒绝启动，不带病运行
    running_timeout_sec()   # 非法超时拒绝启动
    poll_interval_sec()     # 非法轮询间隔拒绝启动
    # 启动恢复：pending 原样保留；stale running 回收为 failed；损坏文件只报告不崩
    # 日志非阻塞：stdout 被管道/服务管理器托管且无人消费时，宁可丢日志不堵服务
    # os.set_blocking 仅 Unix 有（Windows 无此属性，2026-12-18 1 号机部署实测）
    if hasattr(os, "set_blocking"):
        with contextlib.suppress(OSError, ValueError):
            os.set_blocking(sys.stdout.fileno(), False)
    counts = sweep_stale()
    print(f"startup recovery: {counts}")
    server = Server((args.host, args.port), Handler)
    print(f"xinglian agent v0.7 listening on http://{args.host}:{args.port}  tasks={TASKS_DIR} "
          f"max_permission={max_permission()} running_timeout={running_timeout_sec():.0f}s")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
