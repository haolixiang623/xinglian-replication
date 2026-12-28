#!/usr/bin/env python3
"""星链监察轮值岗·异常筛查（脚本先筛，人/异构 agent 只看异常）。

规则（OWNER 2026-12-21 批准 A 案设立）：
- 筛异常：failed/rejected、pending 超 24h、running 心跳超时、认领与标的归属不一致、
  超有效权限执行、done 无回写要点。（巡查使 PA Bot 已于 2026-12-24 按 OWNER 决定移除，不再轮值）
- 异构互审轮值：write/merge 已完成任务须异构复核，轮值序 审查官→副参议→首席工程师（2026-12-25 参议/副参议对调后轮值成员不变，gemini-host-a 现为副参议；参议 codex2 astra 额度节制不入日常轮值），
  避开执行者本人（禁止自审）；已复核任务记 state，不重复派。
- 审计落点：audit-log.jsonl（append-only）+ latest.md（本次筛查报告）。
用法：inspect.py [--snapshot PATH] [--mark-audited TASK_ID ...]
退出码：0 无异常待办；2 有异常或待复核（供 cron 决定是否汇报）。
"""
import argparse, json, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SNAPSHOT = Path.home() / "workspace/xinglian-board/snapshot.json"
STATE = HERE / "state.json"
LOG = HERE / "audit-log.jsonl"
LATEST = HERE / "latest.md"
ROTATION = ["claude-code-host-a", "gemini-host-a", "codex-host-a"]  # 审查官→副参议(gemini-host-a)→首席工程师（巡查使 2026-12-24 移除；2026-12-25 对调后成员不变）
TITLES = {"claude-code-host-a": "审查官", "gemini-host-a": "副参议", "codex-host-a": "首席工程师"}
EFFECTIVE = {}  # 现行执行层六位均 merge（巡查使 readonly 口径随 2026-12-24 移除作废）
RANK = {"readonly": 0, "write": 1, "merge": 2}


def parse_ts(v):
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None


def reviewer_for(executor, offset):
    """轮值取下一位非执行者，避开自审。"""
    for i in range(len(ROTATION)):
        cand = ROTATION[(offset + i) % len(ROTATION)]
        if cand != executor:
            return cand
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", default=str(SNAPSHOT))
    ap.add_argument("--mark-audited", nargs="*", default=[])
    ap.add_argument("--ack", nargs="*", default=[], help="已知异常确认，不再重复报")
    args = ap.parse_args()
    now = datetime.now(timezone(timedelta(hours=8)))
    snap = json.loads(Path(args.snapshot).read_text(encoding="utf-8"))
    tasks = [t for t in snap.get("tasks", []) if not t.get("simulated")]
    state = json.loads(STATE.read_text()) if STATE.exists() else {"audited": [], "rotation_offset": 0}
    if args.mark_audited:
        state["audited"] = sorted(set(state["audited"]) | set(args.mark_audited))
    state["acked"] = sorted(set(state.get("acked", [])) | set(args.ack))
    audited = set(state["audited"]); acked = set(state["acked"])

    anomalies, reviews = [], []
    for t in tasks:
        tid, status = t.get("task_id"), t.get("status")
        executor = t.get("claimed_by") or t.get("target_agent")
        created, claimed = parse_ts(t.get("created_at")), parse_ts(t.get("claimed_at"))
        if status in ("failed", "rejected"):
            anomalies.append((tid, f"{status}：{t.get('error') or '无错误说明'}", executor))
        if status == "pending" and created and now - created > timedelta(hours=24):
            anomalies.append((tid, f"pending 超 24h（自 {t.get('created_at')}）", executor))
        if status == "running" and claimed and now - claimed > timedelta(minutes=35):
            anomalies.append((tid, "running 超 35 分钟疑似心跳失联", executor))
        if t.get("claimed_by") and t.get("target_agent") and t["claimed_by"] != t["target_agent"]:
            anomalies.append((tid, f"认领归属不一致：标 {t['target_agent']} 实 {t['claimed_by']}", executor))
        eff = EFFECTIVE.get(executor, "merge")
        if executor and RANK.get(t.get("permission"), 0) > RANK[eff] and status in ("running", "done"):
            anomalies.append((tid, f"超有效权限执行：{executor} 有效 {eff}，任务 {t.get('permission')}", executor))
        if status == "done" and RANK.get(t.get("permission"), 0) >= 1 and tid not in audited:
            rev = reviewer_for(executor, state["rotation_offset"])
            state["rotation_offset"] += 1
            reviews.append({"task_id": tid, "executor": executor, "reviewer": rev,
                            "reviewer_title": TITLES.get(rev), "permission": t.get("permission"),
                            "title": t.get("title")})

    anomalies = [a for a in anomalies if a[0] not in acked]
    report = {"checked_at": now.isoformat(timespec="seconds"), "tasks_checked": len(tasks),
              "anomalies": [{"task_id": a, "reason": r, "executor": e} for a, r, e in anomalies],
              "pending_reviews": reviews}
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(report, ensure_ascii=False) + "\n")
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    lines = [f"# 星链监察筛查 {report['checked_at']}", f"检查任务 {len(tasks)} 条；异常 {len(anomalies)}；待异构复核 {len(reviews)}。", ""]
    lines += [f"- 异常 {a}：{r}（执行 {e}）" for a, r, e in anomalies] or ["- 无异常"]
    lines += [f"- 待复核 {r['task_id']}《{r['title']}》{r['permission']}：{r['executor']} 执行 → {r['reviewer_title']}（{r['reviewer']}）复核" for r in reviews]
    LATEST.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 2 if (anomalies or reviews) else 0


if __name__ == "__main__":
    sys.exit(main())
