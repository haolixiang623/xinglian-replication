#!/usr/bin/env python3
"""星链 codex-host-b wrapper（host-b官方 Codex，OWNER 2026-12-27 批准共用 Plus 账号）。
30秒轮询驿站，只认领标给自己的 pending，原子认领+回读校验，
codex exec 无头执行，回写三行，上限 merge。readonly=read-only sandbox，
write/merge=danger-full-access（隔离目录）。出网经白名单代理 18081 + CA bundle。
"""
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

XINGLIAN_DIR = Path(os.environ.get("XINGLIAN_DIR", "/opt/xinglian/codex-host-b"))
WORK_DIR = XINGLIAN_DIR / "work"
LOG_FILE = XINGLIAN_DIR / "codex-agent.log"
LOCK_FILE = XINGLIAN_DIR / "codex-agent.lock"
AGENT_ID = os.environ.get("CODEX_AGENT_ID", "codex-host-b")
POLL_SEC = float(os.environ.get("CODEX_POLL_SEC", "30"))
EXEC_TIMEOUT_SEC = float(os.environ.get("CODEX_EXEC_TIMEOUT_SEC", "2700"))
MODEL = os.environ.get("CODEX_AGENT_MODEL", "gpt-6-luna")
MAX_RESULT_CHARS = 12000
URL_RE = re.compile(r"https?://\S+")


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _codex_env():
    """agy 出网环境：本地代理 7897 在监听才注入，否则直连。

    2026-12-21 直连 oauth2 被重置、靠 7897；2026-12-23 7897 停掉后
    无条件注入死代理致 auth failed（62s 超时）连环失败，实测直连
    oauth2/cloudcode 已可达、login --status 与 ping 无代理均成功。
    故每次执行前探活 7897：在才走代理，不在就直连，两条路都保留。
    """
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["NO_COLOR"] = "1"
    env["HOME"] = str(XINGLIAN_DIR / "home")
    env["CODEX_HOME"] = str(XINGLIAN_DIR / "home" / ".codex")
    env.setdefault("SSL_CERT_FILE", str(XINGLIAN_DIR / "ca-bundle.pem"))
    try:
        with socket.create_connection(("127.0.0.1", 18081), timeout=1):
            proxy_up = True
    except OSError:
        proxy_up = False
    if proxy_up:
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            env.setdefault(k, "http://127.0.0.1:18081")
        env.setdefault("NO_PROXY", "127.0.0.1,localhost,relay.example.com")
    else:
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            env.pop(k, None)
    return env


def find_codex_exe():
    override = os.environ.get("CODEX_EXE")
    if override and Path(override).exists():
        return override
    cand = XINGLIAN_DIR / "package/vendor/x86_64-unknown-linux-musl/bin/codex"
    if cand.exists():
        return str(cand)
    import shutil
    return shutil.which("codex")


# --- HTTP 对接 2 号机驿站（2026-12-21 迁移：驿站在 2 号机 Docker，经本机正向隧道 127.0.0.1:18765）---
# 轮询 GET /tasks?target_agent=<self>&status=pending；认领/回写 POST /complete；心跳 POST /heartbeat。
# 只用标准库；密钥只放请求头，不打印、不落日志。
import urllib.error
import urllib.parse
import urllib.request

API_URL = (os.environ.get("XINGLIAN_API_URL") or "http://127.0.0.1:18765").rstrip("/")
KEY_FILE = Path(os.environ.get("XINGLIAN_KEY_FILE") or Path("/opt/xinglian-agents/.xinglian-key"))
HTTP_TIMEOUT_SEC = float(os.environ.get("XINGLIAN_HTTP_TIMEOUT_SEC", "15"))
HTTP_RETRIES = int(os.environ.get("XINGLIAN_HTTP_RETRIES", "4"))


class ApiUnavailable(Exception):
    """网络/隧道临时中断或驿站 5xx，重试后仍失败。"""


def _api_key():
    key = (os.environ.get("XINGLIAN_KEY") or "").strip()
    if key:
        return key
    return KEY_FILE.read_text(encoding="utf-8-sig").strip()


def api_request(method, path, body=None, retries=None):
    """返回 (http_status, payload)。4xx 直接返回；连接失败/5xx 退避重试，仍失败抛 ApiUnavailable。"""
    retries = HTTP_RETRIES if retries is None else retries
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    last = None
    for attempt in range(max(1, retries)):
        try:
            req = urllib.request.Request(API_URL + path, data=data, method=method)
            req.add_header("X-Xinglian-Key", _api_key())
            req.add_header("Accept", "application/json")
            if data is not None:
                req.add_header("Content-Type", "application/json; charset=utf-8")
            # 只访问本机回环隧道，不走系统代理
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=HTTP_TIMEOUT_SEC) as resp:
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
            last = f"http {e.code}"
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            last = f"{type(e).__name__}: {getattr(e, 'reason', e)}"
        if attempt + 1 < max(1, retries):
            time.sleep(min(2 ** attempt, 8))
    raise ApiUnavailable(URL_RE.sub("<url>", f"{method} {path.split('?')[0]} unavailable: {last}")[:200])


def _task_status(task_id):
    code, payload = api_request("GET", "/status?task_id=" + urllib.parse.quote(task_id))
    return code, payload if isinstance(payload, dict) else {}


def _claim(task_id, text):
    """POST /complete status=running 认领；成功后 GET /status 核对仍为 running 且 claimed_by 是自己。
    服务端允许 running->running，但本执行器只从 pending 列表选任务，且单实例锁保证同一 agent 只有一个进程。"""
    body = {"task_id": task_id, "status": "running", "claimed_by": AGENT_ID}
    if text is not None:
        body["progress"] = str(text)
    try:
        code, payload = api_request("POST", "/complete", body)
    except ApiUnavailable as e:
        # 响应丢失时可能其实已认领：查一次状态，确认属于自己且仍 running 才继续执行
        log(f"claim {task_id}: {e}; checking status")
        try:
            sc, st = _task_status(task_id)
        except ApiUnavailable:
            return False
        if sc == 200 and st.get("status") == "running" and st.get("claimed_by") == AGENT_ID:
            return True
        return False
    if code != 200:
        log(f"complete {task_id} claim failed: http {code} {str(payload.get('error', ''))[:200]}")
        return False
    for _ in range(3):
        try:
            sc, st = _task_status(task_id)
        except ApiUnavailable as e:
            log(f"claim {task_id} verify: {e}")
            time.sleep(2)
            continue
        if sc != 200:
            log(f"claim {task_id} verify failed: http {sc}")
            return False
        if st.get("status") != "running" or st.get("claimed_by") != AGENT_ID:
            log(f"claim {task_id} lost: status={st.get('status')} claimed_by={st.get('claimed_by')}")
            return False
        return True
    log(f"claim {task_id} could not be verified, skip execution")
    return False


def complete(task_id, status, text=None):
    """与原 complete.py 调用同签名：claim / heartbeat / done / failed / rejected。"""
    if status == "claim":
        return _claim(task_id, text)
    if status == "heartbeat":
        body = {"task_id": task_id}
        if text is not None:
            body["progress"] = str(text)
        path = "/heartbeat"
    elif status in ("done", "failed", "rejected", "running"):
        body = {"task_id": task_id, "status": status, "claimed_by": AGENT_ID}
        if text is not None:
            if status == "done":
                body["result"] = str(text)
            elif status in ("failed", "rejected"):
                body["error"] = str(text)
            else:
                body["progress"] = str(text)
        path = "/complete"
    else:
        log(f"complete {task_id}: unsupported status {status}")
        return False
    try:
        code, payload = api_request("POST", path, body)
    except ApiUnavailable as e:
        log(f"complete {task_id} {status} failed: {e}")
        return False
    if code != 200:
        log(f"complete {task_id} {status} failed: http {code} {str(payload.get('error', ''))[:200]}")
        return False
    return True


def load_tasks():
    """经 HTTP 只取标给自己的 pending 任务；驿站不可达时抛 ApiUnavailable，由主循环记录后下轮再试。"""
    q = urllib.parse.urlencode({"target_agent": AGENT_ID, "status": "pending"})
    code, payload = api_request("GET", "/tasks?" + q)
    if code != 200 or not isinstance(payload, dict):
        raise ApiUnavailable(f"GET /tasks http {code}")
    tasks = [t for t in (payload.get("tasks") or []) if isinstance(t, dict)]
    return sorted(tasks, key=lambda t: t.get("created_at") or "")
# --- HTTP 对接结束 ---



def select_task(tasks):
    """只选明确标给自己的 pending 任务；未标注/别人的任务一律不碰。"""
    for t in tasks:
        if t.get("status") == "pending" and t.get("target_agent") == AGENT_ID:
            return t
    return None


def build_prompt(task):
    perm = task.get("permission") or "readonly"
    head = (
        "你是星链网络中的 Codex agent（host-b codex-host-b，官方账号与首席/参议共享 Plus 额度，"
        f"全自主权限含合并；本任务权限档：{perm}）。"
        + ("完成下面的任务，只做只读分析，不修改任何文件。"
           if perm == "readonly" else
           "完成下面的任务，可以按指令修改文件、跑测试、提交推送；合并 PR 前必须确认 checks 全绿"
           "（Actions 额度未启动时以本地门禁证据豁免并在 PR 留痕）；"
           "花钱、对外联系、签约必须先停下等 OWNER 确认。")
        + "结果直接作为最终回复输出，简洁、带依据。"
    )
    parts = [
        head + (
            "\n最终回复末尾固定附三行（空写「无」，不省略）：\n"
            "decisions: <你做的关键决定>\n"
            "assumptions: <你的关键假设>\n"
            "skipped: <你跳过/未做的事>"
        ),
        f"\n任务标题：{task.get('title', '')}",
        f"\n任务指令：\n{task.get('instruction', '')}",
    ]
    if task.get("context"):
        parts.append(f"\n上下文：\n{task['context']}")
    return "\n".join(parts)


def build_cmd(exe, prompt, permission="readonly", cwd=None):
    cmd = [exe, "exec", "--skip-git-repo-check", "-m", MODEL,
           "--effort", "high", "-c", 'approval_policy="never"']
    if permission == "readonly":
        cmd += ["-s", "read-only"]
    else:
        cmd += ["-s", "danger-full-access"]
    if cwd:
        cmd += ["-C", str(cwd)]
    cmd.append(prompt)
    return cmd


def run_codex(exe, task):
    task_dir = WORK_DIR / task["task_id"]
    task_dir.mkdir(parents=True, exist_ok=True)
    workdir = task.get("workdir")
    cwd = task_dir
    if workdir:
        wp = Path(workdir)
        try:
            if wp.is_dir() and str(wp.resolve()).startswith(str((XINGLIAN_DIR / "work").resolve())):
                cwd = wp
        except OSError:
            pass
    env = _codex_env()
    started = time.time()
    stop_hb = threading.Event()

    def heartbeat():
        while not stop_hb.wait(60):
            complete(task["task_id"], "heartbeat",
                     f"codex exec running {int(time.time() - started)}s")

    hb = threading.Thread(target=heartbeat, daemon=True)
    hb.start()
    try:
        proc = subprocess.Popen(build_cmd(exe, build_prompt(task), task.get("permission") or "readonly", cwd), env=env,
                                cwd=str(cwd), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            out_b, err_b = proc.communicate(timeout=EXEC_TIMEOUT_SEC + 60)
            exit_code = proc.returncode
        except subprocess.TimeoutExpired:
            proc.kill()
            return None, f"codex timeout after {int(EXEC_TIMEOUT_SEC)}s"
    finally:
        stop_hb.set()
    duration = int(time.time() - started)
    out = out_b.decode("utf-8", errors="replace").strip()
    err = err_b.decode("utf-8", errors="replace").strip()
    if exit_code == 0 and out:
        log(f"task {task['task_id']} done in {duration}s, result {len(out)} chars")
        return out[:MAX_RESULT_CHARS], None
    tail = URL_RE.sub("<url>", (err or out)[-1500:])
    return None, f"codex exit={exit_code} duration={duration}s\n{tail}"


# --- 防孤儿补丁（2026-12-21 监察首跑：claim 后异常被主循环吞、任务 running 成孤儿）---
_last_exe_warn = 0.0


def _sanitize_exc(e):
    """异常摘要：类型+简短原因，URL 脱敏、截断，不含密钥原文。"""
    return URL_RE.sub("<url>", f"{type(e).__name__}: {e}")[:300]


def _exe_ready(exe, finder, label):
    """claim 前校验 exe 存在并重新发现；找不到返回 None（不 claim）。

    选留 pending 而非 claim 后回写 failed：exe 失效是基础设施故障，
    记 failed 会把任务本身标成失败、重试须重派且污染监察复核样本；
    留 pending 则 exe 恢复后自动认领，监察 pending 超时筛查兜底报警。
    """
    global _last_exe_warn
    try:
        fresh = finder()
    except Exception as e:
        fresh = None
        log(f"exe rediscovery error: {_sanitize_exc(e)}")
    for cand in (fresh, exe):
        if cand and Path(cand).exists():
            return cand
    now = time.time()
    if now - _last_exe_warn > 600:
        _last_exe_warn = now
        log(f"WARN {label} exe not found; task left pending (not claimed) "
            f"until exe rediscovered; inspection pending-timeout screening applies")
    return None


def _fail_after_claim(task_id, e):
    """claim 后任何异常必须回写 failed，绝不留 running 孤儿。"""
    log(f"task {task_id} exception after claim: {_sanitize_exc(e)}")
    try:
        complete(task_id, "failed",
                 f"wrapper exception after claim (anti-orphan): {_sanitize_exc(e)}")
    except Exception as e2:
        log(f"task {task_id} anti-orphan failed-write also failed: {_sanitize_exc(e2)}")


def process_one(exe):
    task = select_task(load_tasks())
    if task is None:
        return False
    exe = _exe_ready(exe, find_codex_exe, "codex")
    if exe is None:
        return True  # exe 失效：不 claim，任务留 pending 等重新发现
    task_id = task["task_id"]
    if not complete(task_id, "claim", "codex-host-b wrapper claimed"):
        log(f"task {task_id} claim failed (already taken), skip")
        return True
    log(f"task {task_id} claimed: {task.get('title', '')[:80]}")
    try:
        permission = task.get("permission")
        if permission not in ("readonly", "write", "merge"):
            complete(task_id, "rejected",
                     f"codex-host-b wrapper max_permission=merge, task permission={permission} not executed")
            log(f"task {task_id} rejected: permission above merge")
            return True
        result, error = run_codex(exe, task)
        if result is not None:
            complete(task_id, "done", result)
        else:
            complete(task_id, "failed", error or "codex failed")
            log(f"task {task_id} failed: {(error or '')[:200]}")
        return True
    except Exception as e:  # claim 后异常回写 failed，防孤儿
        _fail_after_claim(task_id, e)


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def acquire_single_instance():
    if LOCK_FILE.exists():
        try:
            pid = int(LOCK_FILE.read_text(encoding="utf-8").strip())
            if pid != os.getpid() and pid_alive(pid):
                return False
        except (OSError, ValueError):
            pass
    LOCK_FILE.write_text(str(os.getpid()), encoding="utf-8")
    return True


def main():
    once = "--once" in sys.argv[1:]
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    if not once and not acquire_single_instance():
        log("another codex-host-b wrapper instance is running, exit")
        return 0
    exe = find_codex_exe()
    if not exe:
        # 不退出：等 exe 重新发现，任务留 pending 不成孤儿
        log("WARN codex executable not found at startup; polling continues, tasks stay pending")
    log(f"codex-host-b wrapper start agent={AGENT_ID} poll={POLL_SEC}s exe={exe} model={MODEL} "
        f"max_permission=merge")
    log(f"transport=http api={API_URL} key_source={'env' if os.environ.get('XINGLIAN_KEY') else KEY_FILE}")
    while True:
        try:
            exe = find_codex_exe() or exe
            process_one(exe)
        except Exception as e:  # 常驻进程不因单任务异常退出
            log(f"loop error: {type(e).__name__}: {e}")
        if once:
            return 0
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    raise SystemExit(main())
