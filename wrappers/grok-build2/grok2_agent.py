#!/usr/bin/env python3
"""星链 Grok Build wrapper agent（跑在 1 号机，Python 标准库零依赖）。

OWNER 2026-12-23 指示安装 Grok Build 并接入星链。与 Grok Bot（PA Bot
巡查使，桌面应用）是两个东西，本 wrapper 只驱动 Grok Build CLI `grok`。

与旧三 wrapper 的区别：驿站队列已迁出 1 号机文件目录（2026-12-21），
旧文件队列冻结；本 wrapper 走驿站 API（127.0.0.1:18765 转发）：
GET /tasks 轮询、POST /complete 认领（pending->running 原子转移，
claimed_by 首次留痕）后回读 /status 校验归属、POST /heartbeat 续命、
POST /complete 回写终态。只认领 target_agent=AGENT_ID（环境变量 GROK_AGENT_ID，默认 grok-build-host-a）的任务；第二账号实例 grok-build2-host-a 以 GROK_HOME=C:\\xinglian\\grok-home-2 隔离凭据。

权限上限 merge（OWNER 2026-12-21 全自主）：
- readonly：--permission-mode dontAsk + --tools Read,Grep,Glob
  + --disallowed-tools write,Shell（工具名大小写敏感，write/Shell 为有效名）。
  原 plan 模式已弃用：2026-12-23 22:09 四条监察复核全 failed
  （exit=0 is_error=True 只回开场白），复现证实 plan 下模型调用需审批工具
  （如 Fetch 拉 GitHub）时 headless 无法询问审批，整轮 cancelled；
  简单 ping 不调工具故未暴露。dontAsk+只读工具白名单（Read/Grep/Glob；WebFetch/Fetch 本身需审批，
  验收复核式任务实测调用即 cancelled，故不给 Web 工具）复现成功且能读文件
  给出复核结论；无 write/Shell/StrReplace 工具面即真只读（写探针实测）。
- write/merge：--permission-mode bypassPermissions --always-approve
  （实测可写文件）；合并须 checks 全绿，花钱/对外/签约须 OWNER 确认，
  写进任务提示词。
- --no-memory --no-subagents；prompt 经 --prompt-file 传入不进命令行
  （-p 与 --prompt-file 互斥，实测 exit=2）。
- 须 Interactive 会话 + GROK_AGENT_HOST_RUNTIME_DIR（SSH 会话 runtime
  解包拒绝访问，实测）；登录态绑交互会话，整机重启持久性未验证。
- 单次调用约 60-80 秒（背景服务启动+模型），超时 1500 秒杀进程树。

用法:
  python grok_agent.py           # 常驻轮询（计划任务自启）
  python grok_agent.py --once    # 最多处理一条任务后退出（测试用）
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

XINGLIAN_DIR = Path(os.environ.get("XINGLIAN_DIR", r"C:\xinglian"))
STATION = os.environ.get("XINGLIAN_STATION_URL", "http://127.0.0.1:18765")
KEY_FILE = Path(os.environ.get("XINGLIAN_KEY_FILE") or (XINGLIAN_DIR / ".xinglian-key"))
WORK_DIR = Path(os.environ.get("GROK_WORK_DIR") or (XINGLIAN_DIR / "grok-work"))
LOG_FILE = Path(os.environ.get("GROK_LOG_FILE") or (XINGLIAN_DIR / "grok-agent.log"))
LOCK_FILE = Path(os.environ.get("GROK_LOCK_FILE") or (XINGLIAN_DIR / "grok-agent.lock"))
AGENT_ID = os.environ.get("GROK_AGENT_ID", "grok-build-host-a")
ROLE_TITLE = os.environ.get("GROK_ROLE_TITLE", "Grok 工程师")
GROK_HOME_DIR = os.environ.get("GROK_HOME")  # second account isolation; None = default ~/.grok
POLL_SEC = float(os.environ.get("GROK_POLL_SEC", "30"))
EXEC_TIMEOUT_SEC = float(os.environ.get("GROK_EXEC_TIMEOUT_SEC", "1500"))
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


def find_grok_exe():
    override = os.environ.get("GROK_EXE")
    if override and Path(override).exists():
        return override
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    cand = home / ".grok" / "bin" / "grok.exe"
    if cand.exists():
        return str(cand)
    import shutil
    return shutil.which("grok")


def _key():
    return KEY_FILE.read_text(encoding="utf-8").strip()


def api(method, path, body=None, timeout=30):
    req = urllib.request.Request(
        STATION + path, method=method,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={"X-Xinglian-Key": _key(), "Content-Type": "application/json",
                 "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:
            return e.code, {}


def complete(task_id, status, text=None):
    body = {"task_id": task_id, "status": status, "claimed_by": AGENT_ID}
    if status == "done":
        body["result"] = text
    elif status in ("failed", "rejected"):
        body["error"] = text
    elif text:
        body["progress"] = text[:500]
    code, resp = api("POST", "/complete", body)
    if code != 200:
        log(f"complete {task_id} {status} http={code} {str(resp)[:200]}")
    return code == 200


def load_tasks():
    code, resp = api("GET", "/tasks")
    if code != 200:
        log(f"GET /tasks http={code}")
        return []
    tasks = resp.get("tasks", [])
    return sorted(tasks, key=lambda t: t.get("created_at") or "")


def select_task(tasks):
    for t in tasks:
        if t.get("status") == "pending" and t.get("target_agent") == AGENT_ID:
            return t
    return None


def build_prompt(task, retry_note=""):
    perm = task.get("permission") or "readonly"
    head = (
        f"你是星链网络中的 Grok Build agent（1 号机，岗位「{ROLE_TITLE}」，"
        "全自主权限含合并）。完成下面的任务，结果直接作为最终回复输出，"
        "简洁、带依据。两道硬门：合并 PR 前必须确认 checks 全绿；"
        "花钱、对外联系、签约必须先停下等 OWNER 确认，不得自行执行。"
        f"本任务权限档：{perm}。"
        + ("本任务只读：不得创建/修改/删除任何文件。你的工具面只有 "
           "Read/Grep/Glob，没有 Shell、写文件和 Web 工具，"
           "不要尝试 shell/git/gh 命令、写文件，也不要调用 Fetch/WebSearch/"
           "WebFetch 或动态 MCP 工具（需审批，headless 调用会整轮取消）；"
           "基于任务内嵌证据与本地只读工具"
           "核对，独立核不到的如实标存疑/未核实，必须给出完整结论，"
           "不要停在开场白。"
           if perm == "readonly" else "")
        + "\n最终回复末尾固定附三行（空写「无」，不省略）：\n"
          "decisions: <你做的关键决定>\n"
          "assumptions: <你的关键假设>\n"
          "skipped: <你跳过/未做的事>"
    )
    if retry_note:
        head += "\n" + retry_note
    parts = [head, f"\n任务标题：{task.get('title', '')}",
             f"\n任务指令：\n{task.get('instruction', '')}"]
    if task.get("context"):
        parts.append(f"\n上下文：\n{task['context']}")
    return "\n".join(parts)


def build_cmd(exe, prompt_file, cwd, permission="readonly"):
    cmd = [exe, "--prompt-file", str(prompt_file),
           "--output-format", "json", "--cwd", str(cwd),
           "--no-memory", "--no-subagents"]
    if permission == "readonly":
        cmd += ["--permission-mode", "dontAsk",
                "--tools", "Read,Grep,Glob",
                "--disallowed-tools", "write,Shell"]
    else:
        cmd += ["--permission-mode", "bypassPermissions", "--always-approve"]
    return cmd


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


def _inject_proxy(env):
    """给 grok 子进程注入本地代理（2026-12-29 实测省约 25s/单、消启动超时：
    直连时 statsig/terms 等启动检查逐个超时干等）。代理端口探活通过才注入，
    代理没开则保持直连不硬断；GROK_PROXY_URL 可覆盖，设空串禁用。"""
    proxy = os.environ.get("GROK_PROXY_URL", "http://127.0.0.1:7890")
    if not proxy:
        return
    import socket
    from urllib.parse import urlparse
    u = urlparse(proxy)
    try:
        with socket.create_connection((u.hostname or "127.0.0.1", u.port or 7890),
                                      timeout=1):
            pass
    except OSError:
        log(f"WARN proxy {proxy} unreachable, grok runs direct")
        return
    for k in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
        env[k] = proxy
    env.setdefault("NO_PROXY", "localhost,127.0.0.1")


def _grok_once(exe, task, retry_note=""):
    task_dir = WORK_DIR / task["task_id"]
    task_dir.mkdir(parents=True, exist_ok=True)
    workdir = task.get("workdir")
    cwd = Path(workdir) if workdir and Path(workdir).is_dir() else task_dir
    prompt_file = task_dir / "prompt.txt"
    prompt_file.write_text(build_prompt(task, retry_note), encoding="utf-8")
    env = dict(os.environ)
    env.setdefault("GROK_AGENT_HOST_RUNTIME_DIR",
                   str(XINGLIAN_DIR / "grok-build" / "runtime"))
    if GROK_HOME_DIR:
        env["GROK_HOME"] = GROK_HOME_DIR
    env["PYTHONUTF8"] = "1"
    started = time.time()
    stop_hb = threading.Event()
    activity = _Activity(cwd)
    # 2026-12-29 根因修复：机动日志被 DEBUG 刷到 38MB，压到 warn；
    # Grok 本身慢（ping~3min/成功单700-1337s），活动摘要供 guard 判活。
    env["RUST_LOG"] = os.environ.get("GROK_RUST_LOG", "warn")
    _inject_proxy(env)

    def heartbeat():
        while not stop_hb.wait(60):
            try:
                api("POST", "/heartbeat",
                    {"task_id": task["task_id"],
                     "progress": f"grok running {int(time.time() - started)}s " + activity.summary()})
            except Exception as e:
                log(f"heartbeat error: {type(e).__name__}")

    hb = threading.Thread(target=heartbeat, daemon=True)
    hb.start()
    try:
        proc = subprocess.Popen(
            build_cmd(exe, prompt_file, cwd, task.get("permission") or "readonly"),
            env=env, cwd=str(cwd), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            out_b, err_b = _tracked_communicate(proc, activity, timeout=EXEC_TIMEOUT_SEC)
            exit_code = proc.returncode
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=30)
            return None, (f"grok timeout after {int(EXEC_TIMEOUT_SEC)}s " + activity.summary())
    finally:
        stop_hb.set()
    duration = int(time.time() - started)
    out = out_b.decode("utf-8", errors="replace").strip()
    err = err_b.decode("utf-8", errors="replace").strip()
    # stdout 可能带 "still waiting for background service" 前缀行，取首个 { 起
    payload = None
    idx = out.find("{")
    if idx >= 0:
        try:
            payload = json.loads(out[idx:])
        except json.JSONDecodeError:
            payload = None
    if payload is not None:
        result = str(payload.get("result") or payload.get("text") or "").strip()
        if exit_code == 0 and not payload.get("is_error") and result:
            models = ",".join((payload.get("modelUsage") or {}).keys())
            log(f"task {task['task_id']} done in {duration}s, "
                f"result {len(result)} chars, model={models}")
            return result[:MAX_RESULT_CHARS], None
        tail = URL_RE.sub("<url>", (result or err)[-1500:])
        err_tail = URL_RE.sub("<url>", err[-800:]) if err else ""
        return None, (f"grok exit={exit_code} is_error={payload.get('is_error')} "
                      f"subtype={payload.get('subtype')} "
                      f"stopReason={payload.get('stopReason')} "
                      f"num_turns={payload.get('num_turns')} "
                      f"duration={duration}s\n{tail}"
                      + (f"\n[stderr] {err_tail}" if err_tail else ""))
    tail = URL_RE.sub("<url>", (err or out)[-1500:])
    return None, f"grok exit={exit_code} duration={duration}s non-json output\n{tail}"



def run_grok(exe, task):
    result, error = _grok_once(exe, task)
    if (result is None and (task.get("permission") or "readonly") == "readonly"
            and error and "permission required" in error):
        log(f"task {task['task_id']} readonly approval-cancelled, retry once "
            "with no-web/no-mcp instruction")
        result, error = _grok_once(
            exe, task,
            retry_note=("注意：上一轮因调用需审批工具（Fetch/Web/MCP）被整轮取消。"
                        "本轮严禁调用 Fetch/WebSearch/WebFetch/动态 MCP 工具，"
                        "只用 Read/Grep/Glob 与任务内嵌证据，直接给出完整结论，"
                        "独立核不到的标存疑/未核实。"))
    return result, error


# --- 防孤儿（同旧三 wrapper 2026-12-21 补丁口径）---
_last_exe_warn = 0.0


def _sanitize_exc(e):
    return URL_RE.sub("<url>", f"{type(e).__name__}: {e}")[:300]


def _exe_ready(exe):
    global _last_exe_warn
    try:
        fresh = find_grok_exe()
    except Exception as e:
        fresh = None
        log(f"exe rediscovery error: {_sanitize_exc(e)}")
    for cand in (fresh, exe):
        if cand and Path(cand).exists():
            return cand
    now = time.time()
    if now - _last_exe_warn > 600:
        _last_exe_warn = now
        log("WARN grok exe not found; task left pending (not claimed)")
    return None


def _fail_after_claim(task_id, e):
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
    exe = _exe_ready(exe)
    if exe is None:
        return True
    task_id = task["task_id"]
    if not complete(task_id, "running", "grok build wrapper claimed"):
        log(f"task {task_id} claim failed (already taken), skip")
        return True
    # 回读校验归属：claimed_by 须为自己，否则不执行（防抢单/串单）
    code, st = api("GET", f"/status?task_id={task_id}")
    if code != 200 or st.get("claimed_by") != AGENT_ID or st.get("status") != "running":
        log(f"task {task_id} claim verify failed http={code} "
            f"claimed_by={st.get('claimed_by')} status={st.get('status')}; not executing")
        return True
    log(f"task {task_id} claimed: {task.get('title', '')[:80]}")
    try:
        permission = task.get("permission")
        if permission not in ("readonly", "write", "merge"):
            complete(task_id, "rejected",
                     f"grok wrapper max_permission=merge, task permission={permission}")
            return True
        result, error = run_grok(exe, task)
        if result is not None:
            complete(task_id, "done", result)
        else:
            complete(task_id, "failed", error or "grok failed")
            log(f"task {task_id} failed: {(error or '')[:200]}")
        return True
    except Exception as e:
        _fail_after_claim(task_id, e)
        return True


def pid_alive(pid):
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                           capture_output=True, text=True, timeout=15)
        return '"python' in r.stdout.lower()
    except Exception:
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
        log("another grok wrapper instance is running, exit")
        return 0
    exe = find_grok_exe()
    if not exe:
        log("WARN grok executable not found at startup; polling continues")
    log(f"grok wrapper start agent={AGENT_ID} poll={POLL_SEC}s exe={exe} "
        f"station={STATION} max_permission=merge")
    while True:
        try:
            exe = find_grok_exe() or exe
            process_one(exe)
        except Exception as e:
            log(f"loop error: {_sanitize_exc(e)}")
        if once:
            return 0
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    raise SystemExit(main())
