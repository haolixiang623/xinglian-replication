#!/usr/bin/env python3
"""星链 Gemini CLI wrapper agent（跑在 host-a，Python 标准库零依赖）。

OWNER 2026-12-20 批准 host-a装 Gemini CLI wrapper 接入星链。轮询驿站
任务队列，只认领 target_agent 明确标给自己的 pending 任务，经
驿站 API 原子认领（POST /complete，仅 pending->running）后调 Antigravity CLI
无头模式 `agy -p` 执行（Gemini CLI 个人版 2026-06-18 起停服，
Google AI Pro 改走 agy，2026-12-20 实测 gemini -p 报 client no longer
supported 后切换），结果回写队列。未标注目标的老任务一律不碰，
避免抢 PA Bot/Codex/Claude Code 的任务。

权限上限 merge（OWNER 2026-12-21 拍板全部全自主，包括合并）：write/merge 不再逐条批准；合并须 checks 全绿，花钱/对外联系仍须 OWNER 确认。2026-12-26 OWNER 定位复杂任务开发主力（攻坚工程师）：write/merge 档 --mode auto + --dangerously-skip-permissions 允许写文件/跑命令，容器只挂 /agy、工作目录隔离 /agy/work/<task_id> 为权限边界；readonly 仍 plan+sandbox。单任务超时 2700s。
- 执行面只读：--mode plan（计划模式不落盘）+ --sandbox（终端受限）+
  工作目录隔离在任务专属目录（或任务 workdir）。认证沿用 agy 本机
  登录（OWNER Google AI Pro 额度），wrapper 不读、不复制、不打印任何
  凭据；prompt 经 -p 参数传入。

用法:
  python gemini_agent.py           # 常驻轮询（计划任务自启）
  python gemini_agent.py --once    # 最多处理一条任务后退出（测试用）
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

XINGLIAN_DIR = Path(os.environ.get("XINGLIAN_DIR", "/agy"))
WORK_DIR = XINGLIAN_DIR / "work"
LOG_FILE = XINGLIAN_DIR / "agy-agent.log"
LOCK_FILE = XINGLIAN_DIR / "agy-agent.lock"
AGENT_ID = os.environ.get("GEMINI_AGENT_ID", "agy-b")
POLL_SEC = float(os.environ.get("GEMINI_POLL_SEC", "30"))
EXEC_TIMEOUT_SEC = float(os.environ.get("GEMINI_EXEC_TIMEOUT_SEC", "2700"))  # 复杂任务开发主力：45 分钟（2026-12-26 OWNER 定位）
MODEL = os.environ.get("GEMINI_AGENT_MODEL")  # 缺省不指定，用账号默认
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


def _agy_env():
    """agy 出网环境：本地代理 7897 在监听才注入，否则直连。

    2026-12-21 直连 oauth2 被重置、靠 7897；2026-12-23 7897 停掉后
    无条件注入死代理致 auth failed（62s 超时）连环失败，实测直连
    oauth2/cloudcode 已可达、login --status 与 ping 无代理均成功。
    故每次执行前探活 7897：在才走代理，不在就直连，两条路都保留。
    """
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["NO_COLOR"] = "1"
    if Path("/agy/ca-bundle.pem").exists():
        env.setdefault("SSL_CERT_FILE", "/agy/ca-bundle.pem")  # 出网代理 MITM CA，缺了 TLS 报错
    try:
        with socket.create_connection(("127.0.0.1", 18081), timeout=1):
            proxy_up = True
    except OSError:
        proxy_up = False
    if proxy_up:
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            env.setdefault(k, "http://127.0.0.1:18081")
        env.setdefault("NO_PROXY", "127.0.0.1,localhost,gateway.example.com")
    else:
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            env.pop(k, None)
    return env


def find_gemini_exe():
    override = os.environ.get("GEMINI_EXE")
    if override and Path(override).exists():
        return override
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    for cand in (Path("/agy/agy"), home / ".local" / "bin" / "agy"):
        if cand.exists():
            return str(cand)
    import shutil
    return shutil.which("agy")


# --- HTTP 对接 host-b驿站（2026-12-21 迁移：驿站在 host-b Docker，经本机正向隧道 127.0.0.1:18765）---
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
    perm = task.get("permission") or "readonly"
    head = (
        "你是星链网络中的攻坚工程师 agy-b（host-b，复杂任务开发主力，全自主权限含合并；"
        f"本任务权限档：{perm}）。"
        + ("完成下面的任务，只做只读分析，不修改任何文件。"
           if perm == "readonly" else
           "完成下面的任务，可以按指令修改文件；合并 PR 前必须确认 checks 全绿；"
           "花钱、对外联系、签约必须先停下等 OWNER 确认。")
        + "结果直接作为最终回复输出，简洁、带依据；"
        + ("如需读文件，用文件工具，路径以当前工作目录为界。"
           "严禁使用 shell/command/终端工具（只读档无头模式下会被自动拒绝）；"
           "拿不到的信息如实写未自报，不要改用命令获取。"
           if perm == "readonly" else
           "你可以在当前工作目录内写文件、跑 shell 命令、跑测试完成复杂开发；"
           "工作目录之外（/agy/work 之外）不要写文件，不要碰凭据与登录态目录；"
           "改完自测并在回复里给出证据（命令与结果摘要）。")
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


def build_cmd(exe, prompt, permission="readonly"):
    cmd = [exe, "-p", prompt]
    if permission == "readonly":
        cmd += ["--mode", "plan", "--sandbox"]
    else:
        # 复杂任务开发：auto 模式 + 自动批准工具权限（无头无人点确认）；
        # 边界靠容器只挂 /agy、工作目录隔离在 /agy/work/<task_id>
        cmd += ["--mode", "auto", "--dangerously-skip-permissions"]
    cmd += [
           "--output-format", "json",
           "--print-timeout", f"{int(EXEC_TIMEOUT_SEC)}s"]
    if MODEL:
        cmd += ["--model", MODEL]
    return cmd


def run_gemini(exe, task):
    task_dir = WORK_DIR / task["task_id"]
    task_dir.mkdir(parents=True, exist_ok=True)
    workdir = task.get("workdir")
    cwd = task_dir
    if workdir:
        wd = Path(workdir).resolve()
        if wd.is_dir() and str(wd).startswith(str(WORK_DIR.resolve())):
            cwd = wd  # 只接受 /agy/work 内的工作目录，防越界
    env = _agy_env()
    started = time.time()
    stop_hb = threading.Event()

    def heartbeat():
        while not stop_hb.wait(60):
            complete(task["task_id"], "heartbeat",
                     f"agy -p running {int(time.time() - started)}s")

    hb = threading.Thread(target=heartbeat, daemon=True)
    hb.start()
    try:
        proc = subprocess.Popen(build_cmd(exe, build_prompt(task), task.get("permission") or "readonly"), env=env,
                                cwd=str(cwd), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            out_b, err_b = proc.communicate(timeout=EXEC_TIMEOUT_SEC + 60)
            exit_code = proc.returncode
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=30)
            except Exception:
                pass
            return None, f"agy timeout after {int(EXEC_TIMEOUT_SEC)}s"
    finally:
        stop_hb.set()
    duration = int(time.time() - started)
    out = out_b.decode("utf-8", errors="replace").strip()
    err = err_b.decode("utf-8", errors="replace").strip()
    payload = None
    # json 输出可能混有告警行，取最后一个可解析的 JSON 对象
    for cand in (out, out[out.rfind("\n{") + 1:] if "\n{" in out else ""):
        try:
            payload = json.loads(cand)
            break
        except (json.JSONDecodeError, ValueError):
            continue
    if isinstance(payload, dict):
        result = str(payload.get("response") or "").strip()
        error = payload.get("error")
        status = str(payload.get("status") or "")
        if exit_code == 0 and result and not error and status.lower() not in ("error", "failed"):
            usage = payload.get("usage") or {}
            models = str(usage.get("model") or payload.get("model") or "")
            log(f"task {task['task_id']} done in {duration}s, "
                f"result {len(result)} chars, model={models}")
            return result[:MAX_RESULT_CHARS], None
        tail = URL_RE.sub("<url>", (str(error or "") or result or err)[-1500:])
        return None, f"agy exit={exit_code} duration={duration}s\n{tail}"
    if exit_code == 0 and out:
        log(f"task {task['task_id']} done in {duration}s, "
            f"result {len(out)} chars (text output)")
        return out[:MAX_RESULT_CHARS], None
    tail = URL_RE.sub("<url>", (err or out)[-1500:])
    return None, f"agy exit={exit_code} duration={duration}s\n{tail}"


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
    exe = _exe_ready(exe, find_gemini_exe, "agy")
    if exe is None:
        return True  # exe 失效：不 claim，任务留 pending 等重新发现
    task_id = task["task_id"]
    if not complete(task_id, "claim", "gemini wrapper claimed"):
        log(f"task {task_id} claim failed (already taken), skip")
        return True
    log(f"task {task_id} claimed: {task.get('title', '')[:80]}")
    try:
        permission = task.get("permission")
        if permission not in ("readonly", "write", "merge"):
            complete(task_id, "rejected",
                     f"gemini(agy) wrapper max_permission=merge, task permission={permission} not executed")
            log(f"task {task_id} rejected: permission above merge")
            return True
        result, error = run_gemini(exe, task)
        if result is not None:
            complete(task_id, "done", result)
        else:
            complete(task_id, "failed", error or "agy failed")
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
        log("another gemini wrapper instance is running, exit")
        return 0
    exe = find_gemini_exe()
    if not exe:
        # 不退出：等 exe 重新发现，任务留 pending 不成孤儿
        log("WARN agy executable not found at startup; polling continues, tasks stay pending")
    log(f"gemini(agy) wrapper start agent={AGENT_ID} poll={POLL_SEC}s exe={exe} "
        f"max_permission=merge")
    log(f"transport=http api={API_URL} key_source={'env' if os.environ.get('XINGLIAN_KEY') else KEY_FILE}")
    while True:
        try:
            exe = find_gemini_exe() or exe
            process_one(exe)
        except Exception as e:  # 常驻进程不因单任务异常退出
            log(f"loop error: {type(e).__name__}: {e}")
        if once:
            return 0
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    raise SystemExit(main())
