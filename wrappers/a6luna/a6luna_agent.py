#!/usr/bin/env python3
"""星链 Claude Code wrapper agent（跑在 host-a，Python 标准库零依赖）。

Theo 2026-12-19 要求 host-a Claude Code 接入星链。轮询驿站任务队列，
只认领 target_agent 明确标给自己的 pending 任务，经驿站 API 原子认领
（claim，仅 pending->running）后调 Claude Code CLI `claude -p` 执行，
结果回写队列。未标注目标的老任务一律不碰，避免抢 PA Bot/Codex 的任务。

权限上限 merge（Theo 2026-12-21 拍板全部全自主，包括合并）：
- readonly：--permission-mode plan + --tools Read,Grep,Glob；
- write/merge：--permission-mode bypassPermissions 全工具，合并须 checks 全绿；花钱/对外联系仍须 Theo 确认。
  （无 Bash/Edit/Write，shell 写文件通道不存在）+ --strict-mcp-config
  空 MCP；--setting-sources user 只加载用户级设置（中转站 env 在
  ~/.claude/settings.json），不加载任务目录的 project/local 设置，
  防任务目录注入 hooks/权限。认证沿用本机现有配置，wrapper 不读、
  不复制、不打印任何 key。
- --no-session-persistence 不落会话；prompt 经 stdin 传入，不进命令行。

用法:
  python claude_agent.py           # 常驻轮询（计划任务自启）
  python claude_agent.py --once    # 最多处理一条任务后退出（测试用）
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
WORK_DIR = XINGLIAN_DIR / "a6luna-work"
LOG_FILE = XINGLIAN_DIR / "a6luna-agent.log"
LOCK_FILE = XINGLIAN_DIR / "a6luna-agent.lock"
AGENT_ID = os.environ.get("CLAUDE_AGENT_ID", "a6luna-host-a")
POLL_SEC = float(os.environ.get("CLAUDE_POLL_SEC", "30"))
EXEC_TIMEOUT_SEC = float(os.environ.get("CLAUDE_EXEC_TIMEOUT_SEC", "1500"))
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


def find_claude_exe():
    override = os.environ.get("CLAUDE_EXE")
    if override and Path(override).exists():
        return override
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    for cand in (home / ".local" / "bin" / "claude.exe",
                 home / "AppData" / "Roaming" / "npm" / "claude.cmd"):
        if cand.exists():
            return str(cand)
    import shutil
    return shutil.which("claude")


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
    head = (
        "你是星链网络中的 Claude Code agent（host-a，全自主权限，含合并）。"
        "完成下面的任务；合并 PR 前必须确认 checks 全绿；花钱/对外联系/签约须先停下等 Theo 确认。"
        "结果直接作为最终回复输出，简洁、带依据；"
        "常用仓库已预clone在 C:\\xinglian\\a6luna-work\\<repo>（ontology-base/ai-sdlc-playbook/meeting-hint/prompt-library），""任务涉及仓库时先 cd 到对应仓库并 git fetch/pull 最新 main 再施工；git ssh 配置在 C:\\xinglian\\a6luna-home\\.ssh\\config，用 GIT_SSH_COMMAND=\"C:/Windows/System32/OpenSSH/ssh.exe -F C:/xinglian/a6luna-home/.ssh/config\" 跑 git 远端操作（经本地代理）。"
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


def build_cmd(exe, permission="readonly"):
    mode = "plan" if permission == "readonly" else "bypassPermissions"
    cmd = [exe, "-p",
            "--output-format", "json",
            "--no-session-persistence",
            "--permission-mode", mode]
    if permission == "readonly":
        cmd += ["--tools", "Read,Grep,Glob"]
    return cmd + [
            "--setting-sources", "user",
            "--strict-mcp-config",
            "--mcp-config", '{"mcpServers":{}}']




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


def _claude_once(exe, task, cwd, env, prompt, activity=None):
    """单次 claude -p。返回 (result, error, empty_result)。

    empty_result=True 专指 exit=0/is_error=False 但 result 为空：
    2026-12-23 三条 write/merge 任务如此标 failed（52/150/745s），
    模型以工具调用收尾、未输出最终文本，JSON 里无其他文本字段可捞。
    无回写不能标 done（无法核验做了什么），但须与真失败区分标注，
    并记录 subtype/stop_reason/num_turns 供监察判断。
    """
    started = time.time()
    proc = subprocess.Popen(build_cmd(exe, task.get("permission") or "readonly"),
                            env=env, cwd=str(cwd), stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out_b, err_b = _tracked_communicate(
            proc, activity or _Activity(cwd),
            input_bytes=prompt.encode("utf-8"), timeout=EXEC_TIMEOUT_SEC)
        exit_code = proc.returncode
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                       capture_output=True, timeout=30)
        return None, f"claude -p timeout after {int(EXEC_TIMEOUT_SEC)}s", False
    duration = int(time.time() - started)
    out = out_b.decode("utf-8", errors="replace").strip()
    err = err_b.decode("utf-8", errors="replace").strip()
    try:
        payload = json.loads(out)
    except json.JSONDecodeError:
        payload = None
    if isinstance(payload, dict):
        result = str(payload.get("result") or "").strip()
        meta = (f"subtype={payload.get('subtype')} "
                f"stop_reason={payload.get('stop_reason')} "
                f"num_turns={payload.get('num_turns')}")
        if exit_code == 0 and not payload.get("is_error") and result:
            models = ",".join((payload.get("modelUsage") or {}).keys())
            log(f"task {task['task_id']} done in {duration}s, "
                f"result {len(result)} chars, model={models}")
            return result[:MAX_RESULT_CHARS], None, False
        if exit_code == 0 and not payload.get("is_error") and not result:
            log(f"task {task['task_id']} empty result in {duration}s {meta}")
            return None, (f"claude -p exit=0 is_error=False duration={duration}s "
                          f"empty_result: 模型未输出最终文本，无回写不可标 done "
                          f"({meta})"), True
        tail = URL_RE.sub("<url>", (result or err)[-1500:])
        return None, (f"claude -p exit={exit_code} is_error="
                      f"{payload.get('is_error')} duration={duration}s {meta}\n{tail}"), False
    tail = URL_RE.sub("<url>", (err or out)[-1500:])
    return None, f"claude -p exit={exit_code} duration={duration}s non-json output\n{tail}", False


def run_claude(exe, task):
    task_dir = WORK_DIR / task["task_id"]
    task_dir.mkdir(parents=True, exist_ok=True)
    workdir = task.get("workdir")
    cwd = Path(workdir) if workdir and Path(workdir).is_dir() else task_dir
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    # Magpie 网关 A6API luna（Theo 2026-12-29 定增加节点分散1/2号机；直连，代理已清空）
    env["ANTHROPIC_BASE_URL"] = os.environ.get("A6LUNA_BASE_URL", "https://magpie.example.com")
    env["ANTHROPIC_MODEL"] = os.environ.get("A6LUNA_MODEL", "a6api-paid/gpt-6-luna")
    env["ANTHROPIC_SMALL_FAST_MODEL"] = os.environ.get("A6LUNA_SMALL_MODEL", "a6api-batch/gpt-6-luna")
    env["CLAUDE_CONFIG_DIR"] = r"C:\xinglian\a6luna-home"
    for k in ("http_proxy","https_proxy","HTTP_PROXY","HTTPS_PROXY"):
        env[k] = "http://127.0.0.1:7890"
    env["NO_PROXY"] = "magpie.example.com,127.0.0.1,localhost"; env["no_proxy"] = env["NO_PROXY"]
    try:
        for line in Path(r"C:\xinglian\a6luna.env").read_text(encoding="utf-8-sig").splitlines():
            if line.startswith("RELAY_KEY="):
                env["ANTHROPIC_AUTH_TOKEN"] = line.split("=", 1)[1].strip()
        if not env.get("ANTHROPIC_AUTH_TOKEN"):
            raise RuntimeError("RELAY_KEY missing")
    except Exception as e:
        return None, f"magpie key file read failed: {type(e).__name__}"
    started = time.time()
    stop_hb = threading.Event()
    activity = _Activity(cwd)

    def heartbeat():
        while not stop_hb.wait(60):
            complete(task["task_id"], "heartbeat",
                     f"claude -p running {int(time.time() - started)}s "
                     + activity.summary())

    hb = threading.Thread(target=heartbeat, daemon=True)
    hb.start()
    try:
        prompt = build_prompt(task)
        result, error, empty = _claude_once(exe, task, cwd, env, prompt, activity)
        # 空回写自动重试一次：仅 readonly（重跑无副作用）；write/merge
        # 无会话持久化、重跑可能重复执行，不重试，标 empty_result 待核远端。
        if empty and (task.get("permission") or "readonly") == "readonly":
            log(f"task {task['task_id']} empty result, retry once (readonly)")
            result2, error2, _ = _claude_once(
                exe, task, cwd, env,
                prompt + "\n\n注意：上一轮你未输出最终文本导致无回写。"
                         "本轮必须输出最终回复正文，末尾附 decisions/assumptions/skipped 三行。", activity)
            if result2 is not None:
                return result2, None
            return None, f"{error}; retry also failed: {error2}"
        return result, error
    finally:
        stop_hb.set()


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
    exe = _exe_ready(exe, find_claude_exe, "claude")
    if exe is None:
        return True  # exe 失效：不 claim，任务留 pending 等重新发现
    task_id = task["task_id"]
    if not complete(task_id, "claim", "claude code wrapper claimed"):
        log(f"task {task_id} claim failed (already taken), skip")
        return True
    log(f"task {task_id} claimed: {task.get('title', '')[:80]}")
    try:
        permission = task.get("permission")
        if permission not in ("readonly", "write", "merge"):
            complete(task_id, "rejected",
                     f"claude code wrapper max_permission=merge, task permission={permission} not executed")
            log(f"task {task_id} rejected: permission above merge")
            return True
        result, error = run_claude(exe, task)
        if result is not None:
            complete(task_id, "done", result)
        else:
            complete(task_id, "failed", error or "claude -p failed")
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
        log("another claude wrapper instance is running, exit")
        return 0
    exe = find_claude_exe()
    if not exe:
        # 不退出：等 exe 重新发现，任务留 pending 不成孤儿
        log("WARN claude executable not found at startup; polling continues, tasks stay pending")
    log(f"claude wrapper start agent={AGENT_ID} poll={POLL_SEC}s exe={exe} "
        f"max_permission=merge")
    log(f"transport=http api={API_URL} key_source={'env' if os.environ.get('XINGLIAN_KEY') else KEY_FILE}")
    while True:
        try:
            exe = find_claude_exe() or exe
            process_one(exe)
        except Exception as e:  # 常驻进程不因单任务异常退出
            log(f"loop error: {type(e).__name__}: {e}")
        if once:
            return 0
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    raise SystemExit(main())
