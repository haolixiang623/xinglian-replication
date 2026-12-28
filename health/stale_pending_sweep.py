#!/usr/bin/env python3
"""陈旧备份 pending 自动回收（OWNER 2026-12-27 20:59「下次避免这种事情」）。

背景：竞速/备份派单同题多单，主单交付后备份 pending 没人回收，
执行官反复认领陈旧单僵尸（opencode-host-a 当晚四次）。

规则（保守，只回收证据确凿的）：
- 只看 pending，running/终态不动；pending 至少等 15 分钟才回收。
- 同题已交付：核心标题相同的 done 单存在，且 done 完成时间不早于
  该 pending 创建前 10 分钟（done 远早于 pending 可能是有意重做，
  只记录不回收）。核心标题 = 去【前缀】、反复剥重试/备份/改派/
  并行/二至五备份/收口/接力等后缀、去标点空格后比对；相等，
  或一者包含另一者且短者 >=8 字。
- 无同题 done 的唯一在途单绝不动；拿不准只进 uncertain 清单。
回收 = POST /complete 标 failed + 三行，记 interventions.jsonl
（action=stale-pending-recycled）。

用法：stale_pending_sweep.py [--live]（默认 dry-run）
long_task_watch.py 每轮调用 sweep() 真回收
（XINGLIAN_STALE_DRY_RUN=1 时只 dry-run）。
"""
import json, os, pathlib, re, sys, urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from health_ledger import fetch_tasks, parse_ts, KEY_FILE  # noqa: E402

BASE = pathlib.Path(__file__).resolve().parent
LOG = BASE / "interventions.jsonl"
TZ = ZoneInfo("Asia/Shanghai")
MIN_AGE_SEC = 15 * 60
DONE_SKEW_SEC = 10 * 60
SUFFIX = re.compile(
    r"(重试\d*|备份\d*|[二三四五六]备份|改派\d*|并行备份|并行|收口|接力|"
    r"再试|重跑|补跑|续跑|retry\d*|backup\d*)$", re.I)


def core_title(title):
    t = (title or "").strip()
    t = re.sub(r"^【[^】]*】", "", t)
    t = re.sub(r"[\s\-_·:：,，.。/\\|()（）\[\]【】]+", "", t).lower()
    prev = None
    while prev != t:
        prev = t
        t = SUFFIX.sub("", t)
    return t


def same_topic(a, b):
    if not a or not b or min(len(a), len(b)) < 6:
        return False
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= 8 and short in long_


def registry_ids():
    try:
        reg = json.loads((pathlib.Path.home() /
            "workspace/proactivity/xinglian-registry.json").read_text())
        agents = reg.get("agents") or reg.get("executors") or []
        if isinstance(agents, dict):
            return set(agents)
        return {a.get("id") or a.get("agent_id") for a in agents}
    except Exception:
        return set()


def find_stale(tasks, now=None):
    now = now or datetime.now(TZ)
    dones = [(core_title(t.get("title")), t) for t in tasks
             if t.get("status") == "done"]
    recycle, uncertain = [], []
    for t in tasks:
        if t.get("status") != "pending":
            continue
        created = parse_ts(t.get("created_at"))
        if not created:
            continue
        age = (now - created.astimezone(TZ)).total_seconds()
        core = core_title(t.get("title"))
        hits = [d for dc, d in dones if same_topic(core, dc)]
        if not hits:
            # 孤儿单：等待超2小时且 target 不在注册表（猜错 id，
            # 永远没人认领）——证据确凿才回收
            ids = registry_ids()
            if age > 2 * 3600 and ids and t.get("target_agent") not in ids:
                recycle.append(
                    {"task_id": t.get("task_id"), "agent": t.get("target_agent"),
                     "title": (t.get("title") or "")[:80],
                     "created_at": t.get("created_at"),
                     "age_min": round(age / 60),
                     "done_evidence": [],
                     "reason": "target不在注册表，孤儿单无人认领"})
            continue
        item = {"task_id": t.get("task_id"), "agent": t.get("target_agent"),
                "title": (t.get("title") or "")[:80],
                "created_at": t.get("created_at"),
                "age_min": round(age / 60),
                "done_evidence": [
                    {"task_id": d.get("task_id"),
                     "title": (d.get("title") or "")[:80],
                     "agent": d.get("claimed_by") or d.get("target_agent"),
                     "completed_at": d.get("completed_at") or d.get("updated_at")}
                    for d in hits[:3]]}
        fresh = False
        for d in hits:
            done_at = parse_ts(d.get("completed_at")) or parse_ts(d.get("updated_at")) or parse_ts(d.get("created_at"))
            if done_at and done_at.astimezone(TZ) >= \
                    created.astimezone(TZ) - timedelta(seconds=DONE_SKEW_SEC):
                fresh = True
        if age >= MIN_AGE_SEC and fresh:
            recycle.append(item)
        else:
            item["why_not"] = ("等待不足15分钟" if age < MIN_AGE_SEC
                               else "同题done远早于本单创建，可能是有意重做")
            uncertain.append(item)
    return recycle, uncertain


def post_failed(key, task_id, evidence):
    result = ("陈旧备份单自动回收：同题已交付，作废防重复认领。"
              f"证据 done 单 {evidence}。\n"
              "decisions: 按 stale_pending_sweep 保守规则自动回收\n"
              "assumptions: 同题 done 即主单已交付\n"
              "skipped: 无")
    body = json.dumps({"task_id": task_id, "status": "failed",
                       "result": result}).encode()
    req = urllib.request.Request(
        "http://127.0.0.1:18766/complete", data=body,
        headers={"X-Xinglian-Key": key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def sweep(tasks, key, dry_run=False):
    recycle, uncertain = find_stale(tasks)
    recycled, errors = [], []
    if not dry_run:
        for item in recycle:
            ev = ",".join(d["task_id"] for d in item["done_evidence"]) or item.get("reason", "")
            try:
                post_failed(key, item["task_id"], ev)
            except Exception as e:
                errors.append({"task_id": item["task_id"],
                               "error": type(e).__name__})
                continue
            rec = {"at": datetime.now(TZ).isoformat(timespec="seconds"),
                   "task_id": item["task_id"],
                   "action": "stale-pending-recycled",
                   "note": f"{item['agent']}「{item['title']}」等待"
                           f"{item['age_min']}分钟，{ev}，自动回收"}
            with LOG.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            recycled.append(item)
    return {"dry_run": dry_run,
            "would_recycle" if dry_run else "recycled":
                recycle if dry_run else recycled,
            "uncertain": uncertain, "errors": errors}


if __name__ == "__main__":
    key = KEY_FILE.read_text(encoding="utf-8").strip()
    tasks, path = fetch_tasks(key)
    live = "--live" in sys.argv and not os.environ.get("XINGLIAN_STALE_DRY_RUN")
    out = sweep(tasks, key, dry_run=not live)
    out["fetch_path"] = path
    out["pending_total"] = sum(1 for t in tasks if t.get("status") == "pending")
    print(json.dumps(out, ensure_ascii=False, indent=2))
