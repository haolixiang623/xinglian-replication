#!/usr/bin/env python3
"""星链 Codex wrapper agent（跑在 1 号机，Python 标准库零依赖）。

轮询驿站任务队列，只认领 target_agent 明确标给自己的 pending 任务，
经驿站 API 原子认领（POST /complete，仅 pending->running）后调 Codex CLI
`codex exec` 沙箱执行（readonly 只读 / write 工作区可写），结果回写队列。未标注目标的老任务一律不碰，
避免抢走 PA Bot 等其他 agent 的任务。

权限上限 merge（OWNER 2026-12-21 拍板全部全自主，包括合并）：write/merge
不再逐条大盘批准；合并须 checks 全绿（门禁），花钱/对外联系仍须 OWNER 确认。
rejected，不擅自升沙箱。认证用隔离 CODEX_HOME（C:\\xinglian\\codex-home），
2026-12-24 起为官方 ChatGPT 登录 + 官方模型（gpt-6-luna）；登录失效时
只记录并回写 failed 待 OWNER 重新官方登录，绝不用中转站 key 重登
（会冲掉官方登录、把模型口径打回中转站）。

用法:
  python codex_agent.py           # 常驻轮询（计划任务自启）
  python codex_agent.py --once    # 最多处理一条任务后退出（测试用）
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

XINGLIAN_DIR = Path(os.environ.get("XINGLIAN_DIR", r"C:\xinglian"))
# 多实例参数化（2026-12-24 新增副参议 codex2-host-a）：默认值为首席工程师
# codex-host-a 现行路径，行为不变；第二实例经环境变量指向独立
# CODEX_HOME/工作目录/日志/单实例锁，模型由各自 CODEX_HOME 的
# config.toml 决定（首席 gpt-6-luna、副参议 gpt-6.3-astra）。
CODEX_HOME = Path(os.environ.get("CODEX_HOME_DIR") or (XINGLIAN_DIR / "codex-home"))
WORK_DIR = Path(os.environ.get("CODEX_WORK_DIR") or (XINGLIAN_DIR / "codex-work"))
LOG_FILE = Path(os.environ.get("CODEX_LOG_FILE") or (XINGLIAN_DIR / "codex-agent.log"))
LOCK_FILE = Path(os.environ.get("CODEX_LOCK_FILE") or (XINGLIAN_DIR / "codex-agent.lock"))
AGENT_ID = os.environ.get("CODEX_AGENT_ID", "codex-host-a")
POLL_SEC = float(os.environ.get("CODEX_POLL_SEC", "30"))
EXEC_TIMEOUT_SEC = float(os.environ.get("CODEX_EXEC_TIMEOUT_SEC", "1500"))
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


def find_codex_exe():
    override = os.environ.get("CODEX_EXE")
    if override and Path(override).exists():
        return override
    # 计划任务会话枚举不了 WindowsApps（权限），部署时把 exe 路径落文件，
    # wrapper 先读文件；应用更新后记录路径失效则枚举 WindowsApps 新版
    # 并回写记录文件（防孤儿补丁 2026-12-21），枚举不到返回 None，
    # process_one 据此不 claim、任务留 pending。
    path_file = XINGLIAN_DIR / "codex-exe-path.txt"
    try:
        recorded = path_file.read_text(encoding="utf-8").strip()
        if recorded and Path(recorded).exists():
            return recorded
    except OSError:
        recorded = ""
    base = Path(r"C:\Program Files\WindowsApps")
    def _ver(d):
        m = re.search(r"_(\d+(?:\.\d+)*)_", d.name)
        return tuple(int(x) for x in m.group(1).split(".")) if m else ()
    try:
        candidates = sorted(base.glob("OpenAI.Codex_*"), key=_ver, reverse=True)
    except OSError:
        candidates = []
    for c in candidates:
        exe = c / "app" / "resources" / "codex.exe"
        if exe.exists():
            try:
                path_file.write_text(str(exe), encoding="utf-8")
                log(f"codex exe rediscovered after update, recorded path refreshed: {exe}")
            except OSError:
                pass
            return str(exe)
    return None

def codex_env():
    env = dict(os.environ)
    env["CODEX_HOME"] = str(CODEX_HOME)
    return env


def ensure_auth(exe):
    """只校验官方 ChatGPT 登录状态，不做任何自愈重登。

    2026-12-24 Codex 已切官方模型（gpt-6-luna，auth_mode=chatgpt）；
    旧逻辑登录失效时用 CC Switch 中转站 key `login --with-api-key`
    重登，会冲掉官方登录并把口径打回中转站，已删除（含 relay_token
    读 key 的死代码，不保留）。失效时记录日志、返回 False，由
    process_one 回写 failed 待 OWNER 重新官方登录。
    """
    try:
        r = subprocess.run([exe, "login", "status"], env=codex_env(),
                           capture_output=True, text=True, timeout=60)
    except Exception as e:
        log(f"auth: login status check error: {_sanitize_exc(e)}; "
            f"awaiting OWNER official re-login, no relay-key fallback")
        return False
    if r.returncode == 0:
        return True
    log("auth: official ChatGPT login unavailable; task will fail awaiting "
        "OWNER official re-login (relay-key re-login removed 2026-12-24)")
    return False


# --- HTTP 对接 2 号机驿站（2026-12-21 迁移：驿站在 2 号机 Docker，经本机正向隧道 127.0.0.1:18765）---
# 轮询 GET /tasks?target_agent=<self>&status=pending；认领/回写 POST /complete；心跳 POST /heartbeat。
# 只用标准库；密钥只放请求头，不打印、不落日志。
import urllib.error
import urllib.parse
import urllib.request

API_URL = (os.environ.get("XINGLIAN_API_URL") or "http://127.0.0.1:18765").rstrip("/")
KEY_FILE = Path(os.environ.get("XINGLIAN_KEY_FILE") or (XINGLIAN_DIR / ".xinglian-key"))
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
    if task.get("permission") in ("write", "merge"):
        head = (
            "你是星链网络中的 Codex agent（1 号机，全自主权限含合并）。"
            "在当前工作目录内完成下面的任务，可以修改文件；git commit/push/合并"
            "按任务指令执行，合并 PR 前必须确认 checks 全绿；花钱、对外联系、"
            "签约必须先停下等 OWNER 确认。完成后在最终回复里列出改动文件清单"
            "与每处改动摘要，并说明验证方式与结果。"
        )
    else:
        head = (
            "你是星链网络中的 Codex agent（1 号机，只读权限）。完成下面的任务，"
            "只做只读分析，不修改任何文件。结果直接作为最终回复输出，简洁、带依据。"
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


def run_codex(exe, task):
    task_dir = WORK_DIR / task["task_id"]
    task_dir.mkdir(parents=True, exist_ok=True)
    out_file = task_dir / "result.txt"
    err_file = task_dir / "stderr.txt"
    # 实测（2026-12-18/19）：交互会话 + unelevated 沙箱才能启动 shell 工具；
    # elevated 超时、SSH 会话全拒；workspace-write 两种模式均挂死，
    # write 任务经 OWNER 2026-12-19 批准用 danger-full-access（逐条大盘批准
    # + 工作目录约束 + 默认不 commit/push 兜底）。
    sandbox = "danger-full-access" if task.get("permission") in ("write","merge") else "read-only"
    workdir = task.get("workdir")
    cwd = Path(workdir) if workdir and Path(workdir).is_dir() else task_dir
    cmd = [exe, "exec", "--sandbox", sandbox, "--skip-git-repo-check",
           "--ephemeral", "--color", "never",
           "-c", 'windows.sandbox="unelevated"',
           "-c", 'approval_policy="never"',
           "-C", str(cwd),
           "-o", str(out_file), build_prompt(task)]
    started = time.time()
    stop_hb = threading.Event()

    def heartbeat():
        while not stop_hb.wait(60):
            complete(task["task_id"], "heartbeat",
                     f"codex exec running {int(time.time() - started)}s")

    hb = threading.Thread(target=heartbeat, daemon=True)
    hb.start()
    try:
        with open(err_file, "w", encoding="utf-8") as err:
            proc = subprocess.Popen(cmd, env=codex_env(), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=err)
            try:
                exit_code = proc.wait(timeout=EXEC_TIMEOUT_SEC)
            except subprocess.TimeoutExpired:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               capture_output=True, timeout=30)
                return None, f"codex exec timeout after {int(EXEC_TIMEOUT_SEC)}s"
    finally:
        stop_hb.set()
    duration = int(time.time() - started)
    result = ""
    if out_file.exists():
        result = out_file.read_text(encoding="utf-8", errors="replace").strip()
    if exit_code == 0 and result:
        log(f"task {task['task_id']} done in {duration}s, result {len(result)} chars")
        return result[:MAX_RESULT_CHARS], None
    tail = ""
    if err_file.exists():
        lines = err_file.read_text(encoding="utf-8", errors="replace").splitlines()
        tail = URL_RE.sub("<url>", "\n".join(lines[-15:]))[:2000]
    return None, f"codex exec exit={exit_code} duration={duration}s\n{tail}"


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
    if not complete(task_id, "claim", "codex wrapper claimed"):
        log(f"task {task_id} claim failed (already taken), skip")
        return True
    log(f"task {task_id} claimed: {task.get('title', '')[:80]}")
    try:
        permission = task.get("permission")
        if permission not in ("readonly", "write", "merge"):
            complete(task_id, "rejected",
                     f"codex wrapper max_permission=merge, task permission="
                     f"{permission} not executed")
            log(f"task {task_id} rejected: permission above merge")
            return True
        # 2026-12-21 OWNER 拍板全自主：write/merge 不再逐条批准，审计留痕照旧。
        if not ensure_auth(exe):
            complete(task_id, "failed",
                     "codex official ChatGPT login unavailable; awaiting OWNER "
                     "official re-login (no relay-key fallback since 2026-12-24)")
            return True
        result, error = run_codex(exe, task)
        if result is not None:
            complete(task_id, "done", result)
        else:
            complete(task_id, "failed", error or "codex exec failed")
            log(f"task {task_id} failed: {(error or '')[:200]}")
        return True
    except Exception as e:  # claim 后异常回写 failed，防孤儿
        _fail_after_claim(task_id, e)


def pid_alive(pid):
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    # pid 可能已被其他进程复用（2026-12-21 实测 lock pid 变 bash，
    # wrapper 误判单实例退出）：须校验镜像名确为 python 才算存活。
    try:
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                           capture_output=True, text=True, timeout=15)
        return '"python' in r.stdout.lower()
    except Exception:
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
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
        log("another codex wrapper instance is running, exit")
        return 0
    exe = find_codex_exe()
    if not exe:
        # 不退出：应用更新窗口内等重新发现，任务留 pending 不成孤儿
        log("WARN codex.exe not found at startup; polling continues, tasks stay pending")
    log(f"codex wrapper start agent={AGENT_ID} poll={POLL_SEC}s exe={exe}")
    log(f"transport=http api={API_URL} key_source={'env' if os.environ.get('XINGLIAN_KEY') else KEY_FILE}")
    while True:
        try:
            # exe 路径含版本号，应用更新后重新发现
            exe = find_codex_exe() or exe
            process_one(exe)
        except Exception as e:  # 常驻进程不因单任务异常退出
            log(f"loop error: {type(e).__name__}: {e}")
        if once:
            return 0
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    raise SystemExit(main())
