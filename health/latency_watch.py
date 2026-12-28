#!/usr/bin/env python3
"""星链时延/稳定性机制（Theo 2026-12-29 定，推荐阈值）。

规则：
- 小单（ping/探活/小单标题，或 readonly 且 L0/L1）中位耗时 >120s
  （样本>=3）标 slow 慢通道；
- 成功率 <50%（样本>=5）标 unstable 不稳定；
- 任一触发：大盘健康点变色（latency_status.json -> snapshot
  health_color）+ 新触发上报（state 去重，恢复后重新武装）；
- 连续 3 个自然日触发（当日样本足够且命中）自动降级：
  注册表 degraded=true，dispatch 禁派关键单（L2/L3 或 merge）；
  指标恢复（近7天双指标达标）自动解除降级。

数据源 tasks.jsonl（health_ledger 每小时增量）。每小时 cron
xinglian-health-ledger 末尾跑本脚本；exit 2 = 有新触发/降级需上报。
"""
import json, pathlib, re, statistics, sys
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

HOME = pathlib.Path.home()
BASE = pathlib.Path(__file__).resolve().parent
LEDGER = BASE / "tasks.jsonl"
STATUS = BASE / "latency_status.json"
STATE = BASE / "latency_state.json"
REGISTRY = HOME / "workspace/proactivity/xinglian-registry.json"
BOARD_AGENTS = HOME / "workspace/xinglian-board/agents.json"
TZ = ZoneInfo("Asia/Shanghai")
SMALL_RE = re.compile(r"ping|探活|小单|healthz|冒烟核查", re.I)
SLOW_MEDIAN_SEC, MIN_SMALL = 120, 3
MIN_SUCCESS_RATE, MIN_TASKS = 0.5, 5
DOWNGRADE_DAYS = 3


def is_small(r):
    if SMALL_RE.search(r.get("title") or ""):
        return True
    return r.get("permission") == "readonly" and r.get("task_level") in ("L0", "L1")


def day_of(r):
    ts = r.get("claimed_at") or r.get("created_at") or ""
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(TZ).date()
    except ValueError:
        return None


def evaluate(records):
    """返回 (flags:set, metrics:dict)。样本不足不判。"""
    flags, m = set(), {"tasks": len(records)}
    small = [r["duration_sec"] for r in records
             if is_small(r) and r.get("duration_sec") is not None
             and r.get("status") == "done"]
    m["small_n"] = len(small)
    m["small_median_sec"] = statistics.median(small) if small else None
    if len(small) >= MIN_SMALL and m["small_median_sec"] > SLOW_MEDIAN_SEC:
        flags.add("slow")
    done = sum(r["status"] == "done" for r in records)
    m["success_rate"] = round(done / len(records), 4) if records else None
    if len(records) >= MIN_TASKS and m["success_rate"] < MIN_SUCCESS_RATE:
        flags.add("unstable")
    return flags, m


def main():
    records = [json.loads(l) for l in LEDGER.read_text(encoding="utf-8").splitlines() if l.strip()] \
        if LEDGER.exists() else []
    today = datetime.now(TZ).date()
    by_agent = defaultdict(list)
    for r in records:
        by_agent[r["agent"]].append(r)
    reg = json.loads(REGISTRY.read_text(encoding="utf-8"))
    reg_ids = {a["agent_id"] for a in reg["agents"]}
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    status, alerts = {}, []
    for agent in sorted(reg_ids):
        rs = by_agent.get(agent, [])
        recent = [r for r in rs if (d := day_of(r)) and d > today - timedelta(days=7)]
        flags, m = evaluate(recent)
        # 连续触发天数：从今天往前数，当日命中才续，样本不足/未命中即断
        streak = 0
        for back in range(0, 14):
            day = today - timedelta(days=back)
            dflags, _ = evaluate([r for r in rs if day_of(r) == day])
            if dflags:
                streak += 1
            elif back == 0:
                continue  # 今天样本未齐不算断，从昨天起算
            else:
                break
        entry = next(a for a in reg["agents"] if a["agent_id"] == agent)
        degraded = bool(entry.get("degraded"))
        if streak >= DOWNGRADE_DAYS and not degraded:
            entry["degraded"] = True
            entry["degraded_note"] = (f"时延机制自动降级 {today}：连续{streak}天"
                                      f"触发{sorted(flags)}，禁派关键单(L2/L3/merge)，指标恢复自动解除")
            degraded = True
            alerts.append(f"{agent} 连续{streak}天触发{sorted(flags)}，已自动降级禁派关键单")
        elif degraded and not flags and len(recent) >= MIN_TASKS:
            entry.pop("degraded", None); entry.pop("degraded_note", None)
            degraded = False
            alerts.append(f"{agent} 指标恢复，已解除降级")
        color = "red" if degraded or len(flags) == 2 else \
                "yellow" if flags else \
                "green" if len(recent) >= MIN_TASKS else "gray"
        status[agent] = {**m, "flags": sorted(flags), "streak_days": streak,
                         "degraded": degraded, "health_color": color}
        prev = set(state.get(agent, []))
        for f in flags - prev:
            alerts.append(f"{agent} 新触发 {f}（小单中位{m['small_median_sec']}s/"
                          f"样本{m['small_n']}，成功率{m['success_rate']}/样本{m['tasks']}）")
        state[agent] = sorted(flags)
    REGISTRY.write_text(json.dumps(reg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    STATUS.write_text(json.dumps({"generated_at": datetime.now(TZ).isoformat(timespec="seconds"),
                                  "thresholds": {"slow_median_sec": SLOW_MEDIAN_SEC,
                                                 "min_success_rate": MIN_SUCCESS_RATE,
                                                 "downgrade_days": DOWNGRADE_DAYS},
                                  "agents": status}, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # 大盘 agents.json 同步健康色/标记（fetch_snapshot 另从 latency_status 合并）
    if BOARD_AGENTS.exists():
        board = json.loads(BOARD_AGENTS.read_text(encoding="utf-8"))
        for a in board.get("agents", []):
            s = status.get(a.get("id"))
            if s:
                a["health_color"] = s["health_color"]
                a["latency_flags"] = s["flags"]
                a["degraded"] = s["degraded"]
        BOARD_AGENTS.write_text(json.dumps(board, ensure_ascii=False, indent=2) + "\n",
                                encoding="utf-8")
    print(json.dumps({"alerts": alerts,
                      "flagged": {k: v for k, v in status.items() if v["flags"] or v["degraded"]}},
                     ensure_ascii=False, indent=2))
    return 2 if alerts else 0


if __name__ == "__main__":
    sys.exit(main())
