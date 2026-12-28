#!/usr/bin/env python3
"""星链通道健康台账（OWNER 2026-12-27：先后台记录，面板后面再说）。

每小时增量拉驿站任务，终态（done/failed/rejected）按 task_id+status
去重追加 tasks.jsonl，并重算 daily/<日期>.json 按执行官汇总。
数据源：常驻隧道 127.0.0.1:18766 优先，失败回退冷搭 host-a 隧道
（口径同 xinglian-board/fetch_snapshot.py）。密钥只读本地文件作
请求头，绝不落盘/打印。失败分类归不了标 unknown，不编造。
"""
import json, os, pathlib, re, socket, statistics, subprocess, sys, time
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

HOME = pathlib.Path.home()
BASE = pathlib.Path(__file__).resolve().parent
LEDGER = BASE / "tasks.jsonl"
DAILY = BASE / "daily"
STATE = BASE / "state.json"
KEY_FILE = HOME / "workspace/tools/.xinglian-key"
SSH_CONFIG = HOME / "workspace/tools/ssh_config_muse"
CONTROL_DIR = HOME / ".cache/xinglian-ssh"
TZ = ZoneInfo("Asia/Shanghai")
TERMINAL = {"done", "failed", "rejected"}


def parse_ts(v):
    if not v or not isinstance(v, str):
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None


def get_json(port, path, key, timeout=30):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 headers={"X-Xinglian-Key": key})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def ssh_base():
    CONTROL_DIR.mkdir(parents=True, exist_ok=True)
    return ["ssh", "-F", str(SSH_CONFIG), "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=15", "-o", "ControlMaster=auto",
            "-o", f"ControlPath={CONTROL_DIR}/%r@%h:%p",
            "-o", "ControlPersist=600", "-o", "ServerAliveInterval=5",
            "-o", "ServerAliveCountMax=2"]


def fetch_cold(key):
    check = subprocess.run([*ssh_base(), "-O", "check", "host-a"],
                           capture_output=True, text=True)
    if check.returncode != 0:
        subprocess.run([*ssh_base(), "host-a", "echo ok"], capture_output=True,
                       text=True, timeout=30, check=True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
    tunnel = subprocess.Popen([*ssh_base(), "-N", "-L",
                               f"{port}:127.0.0.1:18765", "-o",
                               "ExitOnForwardFailure=yes", "host-a"],
                              stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if tunnel.poll() is not None:
                raise RuntimeError("SSH tunnel exited: " +
                                   (tunnel.stderr.read() or "")[-300:])
            try:
                get_json(port, "/health", key, timeout=5)
                return get_json(port, "/tasks?limit=2000", key)["tasks"], "cold-tunnel-fallback"
            except Exception:
                time.sleep(0.2)
        raise RuntimeError("cold tunnel health check timed out")
    finally:
        tunnel.terminate()
        try: tunnel.wait(timeout=5)
        except subprocess.TimeoutExpired: tunnel.kill()


def fetch_tasks(key):
    try:
        return get_json(18766, "/tasks?limit=2000", key)["tasks"], "persistent-tunnel"
    except Exception:
        return fetch_cold(key)


def classify(t):
    """失败分类：只认文本实证，归不了 unknown。done 返回 None。"""
    if t.get("status") == "done":
        return None
    if t.get("status") == "rejected":
        return "rejected"
    # 只看错误头部：wrapper 失败回写常回显任务指令全文，指令里的
    # 「防超时/额度」等词会误分类（2026-12-27 回填抽查实证 3 例）。
    text = (str(t.get("error") or "")[:600] + " " +
            str(t.get("result") or "")[:200])
    low = text.lower()
    if re.search(r"x509|certificate|tls:|ssl", low):
        return "cert"
    if t.get("timed_out") or re.search(
            r"timeout after|timed out|exec timeout|超时退出|执行超时", low):
        return "timeout"
    if "429" in low or "rate limit" in low or "too many requests" in low:
        return "http_429"
    if re.search(r"quota|额度|credits|usage limit|limit reached|insufficient", low):
        return "quota"
    if re.search(r"\b50[234]\b|bad gateway|service unavailable", low):
        return "http_502"
    if re.search(r"\b40[13]\b|authentication|unauthorized|login|登录失效|未登录", low):
        return "auth"
    if "empty" in low or "空回写" in text or not text.strip():
        return "empty" if text.strip() else "unknown"
    return "other"


def to_record(t):
    created, claimed, updated = (parse_ts(t.get(k)) for k in
                                 ("created_at", "claimed_at", "updated_at"))
    return {
        "task_id": t.get("task_id"),
        "target_agent": t.get("target_agent"),
        "claimed_by": t.get("claimed_by"),
        "agent": t.get("claimed_by") or t.get("target_agent") or "unknown",
        "status": t.get("status"),
        "created_at": t.get("created_at"),
        "claimed_at": t.get("claimed_at"),
        "completed_at": t.get("updated_at"),
        "claim_latency_sec": round((claimed - created).total_seconds())
            if created and claimed and claimed >= created else None,
        "duration_sec": round((updated - claimed).total_seconds())
            if claimed and updated and updated >= claimed else None,
        "permission": t.get("permission"),
        "task_level": t.get("task_level"),
        "failure_class": classify(t),
        "title": (t.get("title") or "")[:80],
    }


def pct(vals, q):
    if not vals:
        return None
    vals = sorted(vals)
    return vals[min(len(vals) - 1, int(q * len(vals)))]


def summarize(records):
    by_agent = defaultdict(list)
    for r in records:
        by_agent[r["agent"]].append(r)
    agents = {}
    for agent, rs in sorted(by_agent.items()):
        done = sum(r["status"] == "done" for r in rs)
        failed = sum(r["status"] == "failed" for r in rs)
        rejected = sum(r["status"] == "rejected" for r in rs)
        lat = [r["claim_latency_sec"] for r in rs if r["claim_latency_sec"] is not None]
        dur = [r["duration_sec"] for r in rs if r["duration_sec"] is not None]
        agents[agent] = {
            "tasks": len(rs), "done": done, "failed": failed, "rejected": rejected,
            "success_rate": round(done / len(rs), 4) if rs else None,
            "claim_latency_median_sec": statistics.median(lat) if lat else None,
            "claim_latency_p90_sec": pct(lat, 0.9),
            "duration_median_sec": statistics.median(dur) if dur else None,
            "failure_classes": dict(Counter(r["failure_class"] for r in rs
                                            if r["failure_class"])),
        }
    return agents


def main():
    key = KEY_FILE.read_text(encoding="utf-8").strip()
    tasks, path = fetch_tasks(key)
    seen = set()
    records = []
    if LEDGER.exists():
        for line in LEDGER.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                records.append(r)
                seen.add((r["task_id"], r["status"]))
    new = []
    for t in tasks:
        if t.get("status") in TERMINAL and (t.get("task_id"), t["status"]) not in seen:
            new.append(to_record(t))
    if new:
        with LEDGER.open("a", encoding="utf-8") as f:
            for r in sorted(new, key=lambda x: x["created_at"] or ""):
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        records.extend(new)
    # 每日汇总：按认领日（无认领按创建日）分组，Asia/Shanghai
    by_date = defaultdict(list)
    for r in records:
        ts = parse_ts(r["claimed_at"]) or parse_ts(r["created_at"])
        if ts:
            by_date[ts.astimezone(TZ).date().isoformat()].append(r)
    DAILY.mkdir(parents=True, exist_ok=True)
    for date, rs in by_date.items():
        (DAILY / f"{date}.json").write_text(json.dumps(
            {"date": date, "generated_at": datetime.now(TZ).isoformat(timespec="seconds"),
             "agents": summarize(rs)}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
    today = datetime.now(TZ).date()
    week = [r for d, rs in by_date.items()
            if today - timedelta(days=6) <= datetime.fromisoformat(d).date() <= today
            for r in rs]
    (BASE / "last7d.json").write_text(json.dumps(
        {"window": f"{today - timedelta(days=6)}..{today}",
         "generated_at": datetime.now(TZ).isoformat(timespec="seconds"),
         "agents": summarize(week)}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    state = {"last_run_at": datetime.now(TZ).isoformat(timespec="seconds"),
             "fetch_path": path, "fetched": len(tasks), "new_records": len(new),
             "total_records": len(records), "consecutive_failures": 0}
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                     encoding="utf-8")
    print(json.dumps(state, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # 记录连续失败供 cron 判断是否上报；不打印密钥
        prev = {}
        if STATE.exists():
            try: prev = json.loads(STATE.read_text(encoding="utf-8"))
            except Exception: pass
        STATE.write_text(json.dumps(
            {**prev, "last_failure_at": datetime.now(TZ).isoformat(timespec="seconds"),
             "last_error": str(exc)[:300],
             "consecutive_failures": prev.get("consecutive_failures", 0) + 1},
            ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"FAILED consecutive={prev.get('consecutive_failures', 0) + 1}: {exc}",
              file=sys.stderr)
        sys.exit(1)
