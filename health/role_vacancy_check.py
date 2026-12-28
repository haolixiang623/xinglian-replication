#!/usr/bin/env python3
"""职位空缺/补位机制（2026-12-29 Theo 批准建立）。

规则：
1. 通道不可用（订阅到期/停用/证书不稳/额度耗尽）→ 自动禁派：
   --offline <agent_id> --reason <channel_status> 把注册表+大盘
   dispatchable=false、status=offline，派活层立即拦截，在途单由 guard 改派。
2. 职位空缺检测：key_posts（注册表）中关键职位 holder 不可派 → 空缺报警，
   按 succession 顺序提议首个可派候选补位。提议只输出，不自动改职位——
   晋升/补位/对调必须 Theo 审核批准后才改 role_title（铁律）。
3. 恢复自动复位：--online <agent_id>（须先探活验通：ping 真调用 done）
   自动复位 dispatchable=true、status=active、channel_status=ok 并同步大盘；
   若其原职位已被补位者正式接任，职位复位只生成提议等 Theo 审核，不自动夺位。
4. 大盘显示：role_title/subtitle 带（已下线）标记，职位变动同步 agents.json。

用法：
  role_vacancy_check.py                 # 只读检查，输出空缺+补位提议 JSON
  role_vacancy_check.py --offline ID --reason offline-subscription-expired
  role_vacancy_check.py --online ID     # 探活验通后调用
退出码：0 无空缺 / 2 有空缺待 Theo 审核补位。
"""
import argparse, json, sys
from pathlib import Path

REG = Path.home() / "workspace/proactivity/xinglian-registry.json"
BOARD = Path.home() / "workspace/xinglian-board/agents.json"


def load(p): return json.loads(p.read_text(encoding="utf-8"))
def save(p, d): p.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sync_board(reg):
    board = load(BOARD); by_id = {a["agent_id"]: a for a in reg["agents"]}
    for ba in board["agents"]:
        ra = by_id.get(ba["id"])
        if not ra: continue
        for k in ("role_title", "subtitle", "duty", "dispatch_tier",
                  "dispatchable", "channel_status", "status", "dispatch_block_note", "skeleton_tier"):
            if k in ra: ba[k] = ra[k]
    save(BOARD, board)


def check(reg):
    by_id = {a["agent_id"]: a for a in reg["agents"]}
    vacancies, proposals = [], []
    for post, cfg in reg.get("key_posts", {}).items():
        if cfg.get("vacant_no_fill"):
            continue  # 最小骨架空缺不补（Theo确认），不报警
        holder = by_id.get(cfg.get("holder"))
        if holder and holder.get("dispatchable", True) and holder.get("status") != "offline":
            continue
        vacancies.append({"post": post, "holder": cfg["holder"],
                          "channel_status": (holder or {}).get("channel_status")})
        cand = next((c for c in cfg.get("succession", [])
                     if by_id.get(c, {}).get("dispatchable", False)
                     and by_id[c].get("status") != "offline"), None)
        proposals.append({"post": post, "proposed": cand,
                          "note": "补位须 Theo 审核批准后改 role_title" if cand
                                  else "无可派候选，须新接入/恢复通道，提议 Theo 定"})
    return vacancies, proposals


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline"); ap.add_argument("--online")
    ap.add_argument("--reason", default="channel_unavailable")
    args = ap.parse_args()
    reg = load(REG); by_id = {a["agent_id"]: a for a in reg["agents"]}

    if args.offline:
        a = by_id[args.offline]
        a.update(dispatchable=False, status="offline", channel_status=args.reason)
        if "（已下线）" not in a["role_title"]:
            a["former_role_title"] = a["role_title"]
            a["role_title"] += "（已下线）"
        a["dispatch_block_note"] = f"通道不可用自动禁派（{args.reason}）；恢复探活验通后 --online 复位"
        save(REG, reg); sync_board(reg)
    if args.online:
        a = by_id[args.online]
        a.update(dispatchable=True, status="active", channel_status="ok")
        a.pop("dispatch_block_note", None)
        former = a.get("former_role_title")
        taken = former and reg.get("key_posts", {}).get(former, {}).get("holder") not in (None, args.online)
        if former and not taken:
            a["role_title"] = former  # 职位未被接任，自动复位
        save(REG, reg); sync_board(reg)
        if taken:
            print(json.dumps({"restored_dispatch": args.online,
                              "role_restore_proposal": f"{former} 已由他人接任，复位须 Theo 审核"},
                             ensure_ascii=False))

    vacancies, proposals = check(reg)
    print(json.dumps({"vacancies": vacancies, "proposals": proposals}, ensure_ascii=False, indent=2))
    sys.exit(2 if vacancies else 0)


if __name__ == "__main__":
    main()
