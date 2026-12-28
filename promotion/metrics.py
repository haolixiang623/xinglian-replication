#!/usr/bin/env python3
"""星链晋升机制指标脚本（OWNER 2026-12-25 批准建立，见同目录 README.md）。

数据源：大盘 snapshot.json 任务（驿站 API 窗口 200 条，累计口径受窗口限制）
+ adoption-ledger.jsonl 采纳台账。按 agent 输出近 14 天与累计：
任务数、成功率、返工率、采纳率（样本数）、平均耗时，并按现行正副对做达标判定。

口径与局限：
- 成功率 = done/(done+failed+rejected)；台账标 covered 的 failed/rejected
  （超时后已被后续 done 覆盖、改派撤销）剔除分母，未标的照常计入。
- 返工率 = (台账 rework 标记 + failed 后同题重试近似识别数) / done。
  同题近似：failed 之后出现 done 任务且标题 CJK 二元组 Jaccard 相似度 >=0.35。
  这是近似口径，有误报（同题不同活）与漏报（改标题重试），提议前须人工核对。
- 采纳率只认台账 verdict 记录（adopted=1/partial=0.5/rejected=0），样本<5 标样本不足。
- 本脚本只算指标、给达标判定，绝不改注册表；晋升必须 OWNER 审核（铁律）。
"""
import json, re, sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SNAPSHOT = Path.home() / "workspace/xinglian-board/snapshot.json"
REGISTRY = Path.home() / "workspace/proactivity/xinglian-registry.json"
LEDGER = HERE / "adoption-ledger.jsonl"
TZ = timezone(timedelta(hours=8))
WINDOW_DAYS = 14
PAIRS = [("首席工程师", "副总工程师"), ("参议", "副参议")]


def parse_dt(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def bigrams(title):
    t = re.sub(r"[\s\-_：:（）()\[\]/|]+", "", title or "")
    return {t[i:i + 2] for i in range(len(t) - 1)} if len(t) > 1 else {t}


def load():
    snap = json.loads(SNAPSHOT.read_text())
    reg = json.loads(REGISTRY.read_text())
    ledger = []
    if LEDGER.exists():
        for line in LEDGER.read_text().splitlines():
            line = line.strip()
            if line:
                ledger.append(json.loads(line))
    return snap, reg, ledger


def agent_of(task):
    return task.get("claimed_by") or task.get("target_agent")


def compute(tasks, ledger, since=None):
    covered = {e["task_id"] for e in ledger if e.get("covered") and e.get("task_id")}
    rework_marks = defaultdict(int)
    adoption = defaultdict(lambda: [0.0, 0])
    for e in ledger:
        d = parse_dt(e.get("date"))
        if since and d and d.replace(tzinfo=TZ) < since:
            continue
        if e.get("rework"):
            rework_marks[e["agent_id"]] += 1
        if e.get("verdict") in ("adopted", "partial", "rejected"):
            adoption[e["agent_id"]][0] += {"adopted": 1, "partial": 0.5, "rejected": 0}[e["verdict"]]
            adoption[e["agent_id"]][1] += 1
    sel = []
    for t in tasks:
        if t.get("status") not in ("done", "failed", "rejected"):
            continue
        ts = parse_dt(t.get("updated_at") or t.get("created_at"))
        if since and (ts is None or ts < since):
            continue
        sel.append(t)
    stats = defaultdict(lambda: {"done": 0, "failed": 0, "rejected": 0, "covered_excluded": 0,
                                  "durations": [], "rework_approx": 0})
    dones = [t for t in sel if t["status"] == "done"]
    done_bg = [(parse_dt(t.get("updated_at") or t.get("created_at")), bigrams(t.get("title"))) for t in dones]
    for t in sel:
        a = agent_of(t)
        if not a:
            continue
        s = stats[a]
        if t["task_id"] in covered and t["status"] in ("failed", "rejected"):
            s["covered_excluded"] += 1
            continue
        s[t["status"]] += 1
        if t["status"] == "done" and t.get("duration_sec"):
            s["durations"].append(t["duration_sec"])
        if t["status"] == "failed":
            ts = parse_dt(t.get("updated_at") or t.get("created_at"))
            fb = bigrams(t.get("title"))
            for dts, dbg in done_bg:
                if ts and dts and dts > ts and fb and dbg:
                    if len(fb & dbg) / len(fb | dbg) >= 0.35:
                        s["rework_approx"] += 1
                        break
    out = {}
    for a, s in stats.items():
        denom = s["done"] + s["failed"] + s["rejected"]
        score, samples = adoption.get(a, [0.0, 0])
        rework = rework_marks.get(a, 0) + s["rework_approx"]
        out[a] = {
            "tasks_terminal": denom, "done": s["done"], "failed": s["failed"],
            "rejected": s["rejected"], "covered_excluded": s["covered_excluded"],
            "success_rate": round(s["done"] / denom, 4) if denom else None,
            "rework_count": rework,
            "rework_rate": round(rework / s["done"], 4) if s["done"] else None,
            "adoption_samples": samples,
            "adoption_rate": round(score / samples, 4) if samples else None,
            "avg_duration_sec": round(sum(s["durations"]) / len(s["durations"])) if s["durations"] else None,
        }
    for a, (score, samples) in adoption.items():
        if a not in out:
            out[a] = {"tasks_terminal": 0, "done": 0, "failed": 0, "rejected": 0, "covered_excluded": 0,
                      "success_rate": None, "rework_count": rework_marks.get(a, 0), "rework_rate": None,
                      "adoption_samples": samples,
                      "adoption_rate": round(score / samples, 4) if samples else None,
                      "avg_duration_sec": None}
    return out


def pct(v):
    return "—" if v is None else f"{v * 100:.1f}%"


def main():
    snap, reg, ledger = load()
    roles = {a["agent_id"]: a["role_title"] for a in reg["agents"]}
    tiers = {a["agent_id"]: a.get("dispatch_tier") for a in reg["agents"]}
    now = datetime.now(TZ)
    since = now - timedelta(days=WINDOW_DAYS)
    win = compute(snap.get("tasks", []), ledger, since)
    total = compute(snap.get("tasks", []), ledger, None)
    agents = [a["agent_id"] for a in reg["agents"]]
    if "--json" in sys.argv:
        print(json.dumps({"generated_at": now.isoformat(), "window_days": WINDOW_DAYS,
                          "snapshot_fetched_at": snap.get("fetched_at"), "roles": roles,
                          "window": win, "cumulative": total}, ensure_ascii=False, indent=2))
        return
    print(f"# 星链晋升指标 {now:%Y-%m-%d %H:%M}（窗口近 {WINDOW_DAYS} 天；快照 {snap.get('fetched_at')}，任务窗口 {len(snap.get('tasks', []))} 条）")
    print("口径：成功率=done/(done+failed+rejected)，台账 covered 剔除；返工=台账标记+failed后同题重试近似；采纳只认台账。")
    empty = {"tasks_terminal": 0, "done": 0, "failed": 0, "success_rate": None, "rework_rate": None,
             "rework_count": 0, "adoption_rate": None, "adoption_samples": 0, "avg_duration_sec": None}
    for label, data in [(f"近 {WINDOW_DAYS} 天", win), ("累计（快照窗口内）", total)]:
        print(f"\n## {label}")
        print("| 岗位 | agent | 终态任务 | done | failed | 成功率 | 返工率(数) | 采纳率(样本) | 平均耗时s | 成本档 |")
        print("|---|---|---|---|---|---|---|---|---|---|")
        for a in agents:
            s = data.get(a, empty)
            adopt = pct(s["adoption_rate"]) + f"({s['adoption_samples']})"
            if s["adoption_samples"] < 5:
                adopt += " 样本不足"
            print(f"| {roles.get(a)} | {a} | {s['tasks_terminal']} | {s['done']} | {s['failed']} | "
                  f"{pct(s['success_rate'])} | {pct(s['rework_rate'])}({s['rework_count']}) | {adopt} | "
                  f"{s['avg_duration_sec'] or '—'} | {tiers.get(a)} |")
    print("\n## 正副对达标判定（提议门槛：采纳样本≥5、任务样本≥10；副职采纳≥70%且高于正职15pp、成功≥85%、返工≤15%）")
    by_role = {v: k for k, v in roles.items()}
    for chief, deputy in PAIRS:
        ca, da = by_role.get(chief), by_role.get(deputy)
        cs, ds = win.get(ca, {}), win.get(da, {})
        reasons = []
        if ds.get("adoption_samples", 0) < 5:
            reasons.append(f"副职采纳样本 {ds.get('adoption_samples', 0)}/5 不足")
        if ds.get("tasks_terminal", 0) < 10:
            reasons.append(f"副职任务样本 {ds.get('tasks_terminal', 0)}/10 不足")
        if cs.get("adoption_samples", 0) < 5:
            reasons.append(f"正职采纳样本 {cs.get('adoption_samples', 0)}/5 不足，无法比采纳率差")
        if not reasons:
            if ds["adoption_rate"] < 0.70:
                reasons.append(f"副职采纳率 {pct(ds['adoption_rate'])} <70%")
            if ds["adoption_rate"] - cs["adoption_rate"] < 0.15:
                reasons.append("采纳率差 <15pp")
            if (ds["success_rate"] or 0) < 0.85:
                reasons.append(f"副职成功率 {pct(ds['success_rate'])} <85%")
            if (ds["rework_rate"] or 1) > 0.15:
                reasons.append(f"副职返工率 {pct(ds['rework_rate'])} >15%")
        verdict = "可提议晋升对调（须 OWNER 审核）" if not reasons else "不提议：" + "；".join(reasons)
        print(f"- {chief}({ca}) / {deputy}({da})：{verdict}")
    print("\n铁律：本脚本只算指标。晋升/降职/对调必须 OWNER 审核批准后才改注册表与大盘，绝不自动生效。")


if __name__ == "__main__":
    main()
