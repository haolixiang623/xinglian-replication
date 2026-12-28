#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""星链 OpenCode 学习工程师 wrapper（1 号机，官方客户端免费模型）。
30 秒轮询驿站 127.0.0.1:18765，只认领 opencode-host-a；模型 fallback 链
mimo-v2.6-flash-free -> deepseek-v4.1-flash-free -> big-pickle（免费层偶发
server error）。readonly 用 plan agent，write/merge 用 build + --auto。
权限上限 merge；checks 全绿才合；花钱/对外/签约等 OWNER 确认。
结果截断 12000，超时 1500 秒。"""
import json, os, re, subprocess, sys, threading, time
import urllib.error, urllib.parse, urllib.request

AGENT_ID = "opencode-host-a"
MODELS = ["opencode/mimo-v2.6-flash-free", "opencode/deepseek-v4.1-flash-free", "opencode/big-pickle"]
BASE = r"C:\xinglian"
HOME_DIR = os.path.join(BASE, "opencode-home")
WORK_DIR = os.path.join(BASE, "opencode-work")
LOG_FILE = os.path.join(BASE, "opencode-agent.log")
LOCK_FILE = os.path.join(BASE, "opencode-agent.lock")
EXE = os.path.join(HOME_DIR, "opencode.cmd")
API_URL = "http://127.0.0.1:18765"
KEY_FILE = os.path.join(BASE, ".xinglian-key")
POLL_SEC, EXEC_TIMEOUT_SEC, MAX_RESULT_CHARS = 30, 1500, 12000
URL_RE = re.compile(r"https?://\S+")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

def log(msg):
    line = "%s %s" % (time.strftime("%Y-%m-%dT%H:%M:%S%z"), msg)
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f: f.write(line + "\n")
    except OSError: pass

def _key():
    with open(KEY_FILE, encoding="utf-8-sig") as f: return f.read().strip()

class ApiUnavailable(Exception): pass

def api(method, path, body=None):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
    last = None
    for attempt in range(4):
        try:
            req = urllib.request.Request(API_URL + path, data=data, method=method)
            req.add_header("X-Xinglian-Key", _key()); req.add_header("Accept", "application/json")
            if data is not None: req.add_header("Content-Type", "application/json; charset=utf-8")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=15) as r:
                raw = r.read().decode("utf-8", "replace")
                return r.status, (json.loads(raw) if raw.strip() else {})
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try: payload = json.loads(raw) if raw.strip() else {}
            except ValueError: payload = {"error": raw[:200]}
            if e.code < 500: return e.code, payload
            last = "http %s" % e.code
        except Exception as e:
            last = "%s: %s" % (type(e).__name__, getattr(e, "reason", e))
        if attempt < 3: time.sleep(min(2 ** attempt, 8))
    raise ApiUnavailable("%s %s unavailable: %s" % (method, path.split("?")[0], last))

def status(task_id):
    c, p = api("GET", "/status?task_id=" + urllib.parse.quote(task_id))
    return c, p if isinstance(p, dict) else {}

def claim(task_id):
    try:
        c, _ = api("POST", "/complete", {"task_id": task_id, "status": "running",
                                         "claimed_by": AGENT_ID, "progress": "opencode wrapper claimed"})
    except ApiUnavailable:
        try: sc, st = status(task_id)
        except ApiUnavailable: return False
        return sc == 200 and st.get("status") == "running" and st.get("claimed_by") == AGENT_ID
    if c != 200: return False
    for _ in range(3):
        try: sc, st = status(task_id)
        except ApiUnavailable: time.sleep(2); continue
        return sc == 200 and st.get("status") == "running" and st.get("claimed_by") == AGENT_ID
    return False

def complete(task_id, st, text=None):
    if st == "heartbeat":
        path, body = "/heartbeat", {"task_id": task_id, "progress": str(text or "")}
    else:
        path = "/complete"
        body = {"task_id": task_id, "status": st, "claimed_by": AGENT_ID}
        if text is not None: body["result" if st == "done" else "error"] = str(text)
    try: c, _ = api("POST", path, body)
    except ApiUnavailable as e: log("complete %s %s failed: %s" % (task_id, st, e)); return False
    return c == 200

def load_tasks():
    q = urllib.parse.urlencode({"target_agent": AGENT_ID, "status": "pending"})
    c, p = api("GET", "/tasks?" + q)
    if c != 200 or not isinstance(p, dict): raise ApiUnavailable("GET /tasks http %s" % c)
    return sorted([t for t in (p.get("tasks") or []) if isinstance(t, dict)],
                  key=lambda t: t.get("created_at") or "")

def build_prompt(task):
    perm = task.get("permission") or "readonly"
    head = ("你是星链网络中的学习工程师 agent（1 号机 opencode-host-a，OpenCode 官方客户端免费模型，"
            "权限 %s，全自主含合并）。在当前工作目录内完成任务；合并 PR 前必须确认 checks 全绿"
            "（GitHub Actions 因账单/额度 job 未启动、非代码红时，以本地门禁证据合并并在 PR 留痕明示豁免；"
            "代码真红不合）；花钱/对外联系/签约必须先停下等 OWNER 确认。结果直接作为最终回复输出，"
            "简洁、带依据，列改动文件与验证结果。" % perm)
    if perm == "readonly":
        head += "本任务为 readonly：只读不写，禁止修改/新建/删除任何文件，禁止 git commit/push 与任何对外动作；核不到就如实说未核到。"
    parts = [head + "\n最终回复末尾固定附三行（空写「无」，不省略）：\n"
             "decisions: <你做的关键决定>\nassumptions: <你的关键假设>\nskipped: <你跳过/未做的事>",
             "\n任务标题：%s" % task.get("title", ""),
             "\n任务指令：\n%s" % task.get("instruction", "")]
    if task.get("context"): parts.append("\n上下文：\n%s" % task["context"])
    return "\n".join(parts)

def run_once(task, prompt):
    perm = task.get("permission") or "readonly"
    prompt_file = os.path.join(WORK_DIR, ".task-prompt.md")
    with open(prompt_file, "w", encoding="utf-8") as f: f.write(prompt)
    env = dict(os.environ)
    env.update({"OPENCODE_CONFIG_DIR": os.path.join(HOME_DIR, "config"),
                "XDG_DATA_HOME": os.path.join(HOME_DIR, "data"),
                "XDG_CONFIG_HOME": os.path.join(HOME_DIR, "xdgconfig")})
    # 代理探活：7897 在监听才注入（与副参议同口径）
    import socket
    s = socket.socket()
    try:
        s.settimeout(2); s.connect(("127.0.0.1", 7897)); proxy = True
    except OSError: proxy = False
    finally: s.close()
    if proxy:
        env["HTTP_PROXY"] = env["HTTPS_PROXY"] = "http://127.0.0.1:7897"
        env["NO_PROXY"] = "127.0.0.1,localhost,relay.example.com"
    errors = []
    for model in MODELS:
        cmd = [EXE, "run", "-m", model, "--format", "json",
               "--agent", "plan" if perm == "readonly" else "build",
               "按附件 .task-prompt.md 中的指令完成任务，最终回复按附件要求输出。", "-f", prompt_file]
        if perm != "readonly": cmd.insert(2, "--auto")
        started = time.time()
        try:
            proc = subprocess.run(cmd, cwd=WORK_DIR, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  timeout=EXEC_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            return None, "opencode timeout after %ss model=%s" % (EXEC_TIMEOUT_SEC, model)
        out = ANSI_RE.sub("", proc.stdout.decode("utf-8", "replace"))
        err = ANSI_RE.sub("", proc.stderr.decode("utf-8", "replace"))
        texts = []
        for line in out.splitlines():
            line = line.strip()
            if not line.startswith("{"): continue
            try: ev = json.loads(line)
            except ValueError: continue
            part = ev.get("part") or {}
            if ev.get("type") == "text" and part.get("text"): texts.append(part["text"])
            if ev.get("type") == "error":
                errors.append("%s: %s" % (model, str(ev.get("error"))[:200]))
        result = "\n".join(texts).strip()
        if proc.returncode == 0 and result:
            log("task %s done model=%s in %ss %s chars" % (task["task_id"], model, int(time.time()-started), len(result)))
            return result[:MAX_RESULT_CHARS], None
        tail = URL_RE.sub("<url>", (err or out)[-500:])
        errors.append("%s exit=%s %s" % (model, proc.returncode, tail))
        log("task %s model %s failed, fallback" % (task["task_id"], model))
        time.sleep(15)
    return None, "opencode all free models failed: " + " | ".join(errors)[:2000]

def process_one():
    tasks = load_tasks()
    task = next((t for t in tasks if t.get("status") == "pending" and t.get("target_agent") == AGENT_ID), None)
    if task is None: return False
    if not os.path.exists(EXE):
        log("WARN opencode exe missing; task left pending"); return True
    tid = task["task_id"]
    if not claim(tid): log("task %s claim failed" % tid); return True
    log("task %s claimed: %s" % (tid, str(task.get("title", ""))[:80]))
    started, stop = time.time(), threading.Event()
    def hb():
        while not stop.wait(60):
            complete(tid, "heartbeat", "%s running %ss" % (AGENT_ID, int(time.time()-started)))
    threading.Thread(target=hb, daemon=True).start()
    try:
        perm = task.get("permission")
        if perm not in ("readonly", "write", "merge"):
            complete(tid, "rejected", "wrapper max_permission=merge, task permission=%s" % perm); return True
        result, error = run_once(task, build_prompt(task))
        if result is not None: complete(tid, "done", result)
        else:
            complete(tid, "failed", error or "execution failed")
            log("task %s failed: %s" % (tid, str(error)[:200]))
        return True
    except Exception as e:
        log("task %s exception after claim: %s" % (tid, e))
        try: complete(tid, "failed", "wrapper exception after claim (anti-orphan): %s: %s" % (type(e).__name__, str(e)[:300]))
        except Exception: pass
        return True
    finally: stop.set()

def acquire():
    if os.path.exists(LOCK_FILE):
        try:
            pid = int(open(LOCK_FILE, encoding="utf-8").read().strip())
            if pid != os.getpid():
                out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid],
                                     stdout=subprocess.PIPE, timeout=15).stdout.decode("gbk", "replace")
                if "python" in out.lower(): return False
        except Exception: pass
    with open(LOCK_FILE, "w", encoding="utf-8") as f: f.write(str(os.getpid()))
    return True

def main():
    for d in (HOME_DIR, WORK_DIR): os.makedirs(d, exist_ok=True)
    if not acquire(): log("another wrapper instance running, exit"); return 0
    log("wrapper start agent=%s models=%s poll=%ss max_permission=merge" % (AGENT_ID, MODELS, POLL_SEC))
    while True:
        try: process_one()
        except Exception as e: log("loop error: %s: %s" % (type(e).__name__, e))
        time.sleep(POLL_SEC)

if __name__ == "__main__":
    sys.exit(main())
