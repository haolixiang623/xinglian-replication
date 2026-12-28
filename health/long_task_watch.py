#!/usr/bin/env python3
"""星链长任务盯守（2026-12-28 Theo 定口径，取代 12-27 的 30 分钟线）。

执行超时约 25 分钟：claimed 超 25 分钟仍无回写的列为超限。
处置分流在 guard.heartbeat_sweep：心跳活且远端有产出（PR/分支）
等跑完不改派；心跳停 >5 分钟或超时无远端产出自动改派。
同一单只报一次（state 去重），
终态/消失后清除。处置结果经 `handled` 子命令回写 interventions.jsonl。

用法：
  long_task_watch.py                # 检查，输出 JSON（new_alerts 为本轮新超限）
  long_task_watch.py handled <task_id> <action> <note...>
"""
import json, os, pathlib, sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from health_ledger import fetch_tasks, parse_ts, KEY_FILE  # noqa: E402

BASE = pathlib.Path(__file__).resolve().parent
STATE = BASE / "long_watch_state.json"
LOG = BASE / "interventions.jsonl"
TZ = ZoneInfo("Asia/Shanghai")
LIMIT_SEC = 25 * 60


def load_state():
    if STATE.exists():
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"reported": {}}


def save_state(state):
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                     encoding="utf-8")


def check():
    key = KEY_FILE.read_text(encoding="utf-8").strip()
    tasks, path = fetch_tasks(key)
    now = datetime.now(TZ)
    state = load_state()
    reported = state.get("reported", {})
    active, new_alerts = [], []
    running_ids = set()
    for t in tasks:
        if t.get("status") != "running":
            continue
        running_ids.add(t.get("task_id"))
        claimed = parse_ts(t.get("claimed_at")) or parse_ts(t.get("created_at"))
        if not claimed:
            continue
        elapsed = (now - claimed.astimezone(TZ)).total_seconds()
        if elapsed <= LIMIT_SEC:
            continue
        hb = parse_ts(t.get("heartbeat_at"))
        item = {
            "task_id": t.get("task_id"),
            "agent": t.get("claimed_by") or t.get("target_agent"),
            "title": (t.get("title") or "")[:80],
            "permission": t.get("permission"),
            "claimed_at": t.get("claimed_at"),
            "elapsed_min": round(elapsed / 60),
            "heartbeat_age_sec": round((now - hb.astimezone(TZ)).total_seconds())
                if hb else None,
            "progress": (t.get("progress") or "")[:120],
        }
        active.append(item)
        if item["task_id"] not in reported:
            reported[item["task_id"]] = {
                "first_reported_at": now.isoformat(timespec="seconds"),
                "agent": item["agent"], "title": item["title"],
                "elapsed_min_at_report": item["elapsed_min"],
                "handled": None,
            }
            new_alerts.append(item)
    # 终态/消失的单从 reported 清除（处置记录留在 interventions.jsonl）
    cleared = [tid for tid in reported if tid not in running_ids]
    for tid in cleared:
        del reported[tid]
    state = {"reported": reported,
             "last_run_at": now.isoformat(timespec="seconds"),
             "fetch_path": path}
    save_state(state)
    # 陈旧备份 pending 自动回收（2026-12-27 Theo「下次避免这种事情」）
    try:
        from stale_pending_sweep import sweep
        stale = sweep(tasks, key,
                      dry_run=bool(os.environ.get("XINGLIAN_STALE_DRY_RUN")))
    except Exception as e:
        stale = {"error": type(e).__name__}
    # 假在跑/假done防护：超时25分钟分流（有产出等跑完/心跳停或无产出改派）+三方对账
    try:
        from guard import heartbeat_sweep, reconcile, load_registry, \
            load_state as guard_load, save_state as guard_save
        gstate = guard_load()
        guard_out = {
            "heartbeat": heartbeat_sweep(
                tasks, key, load_registry(), gstate,
                dry_run=bool(os.environ.get("XINGLIAN_GUARD_DRY_RUN"))),
            "reconcile": reconcile(tasks, gstate)}
        guard_save(gstate)
    except Exception as e:
        guard_out = {"error": type(e).__name__}
    print(json.dumps({"checked_at": state["last_run_at"], "fetch_path": path,
                      "guard": guard_out,
                      "stale_pending": stale,
                      "limit_min": LIMIT_SEC // 60,
                      "new_alerts": new_alerts, "active_over_limit": active,
                      "cleared": cleared}, ensure_ascii=False))


def handled(task_id, action, note):
    now = datetime.now(TZ).isoformat(timespec="seconds")
    rec = {"at": now, "task_id": task_id, "action": action, "note": note}
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    state = load_state()
    if task_id in state.get("reported", {}):
        state["reported"][task_id]["handled"] = rec
        save_state(state)
    print(json.dumps(rec, ensure_ascii=False))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "handled":
        handled(sys.argv[2], sys.argv[3], " ".join(sys.argv[4:]))
    else:
        check()
