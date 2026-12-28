# 星链监察轮值岗（2026-12-21 OWNER 批准 A 案设立）
- 轮值序：审查官(claude-code-host-a)→副参议(gemini-host-a)→首席工程师(codex-host-a)（2026-12-25 参议/副参议对调，轮值成员不变）（巡查使 pa-bot 已于 2026-12-24 按 OWNER 决定移除），避开执行者禁止自审。
- 脚本先筛：inspect.py 读大盘 snapshot 真实任务，筛 failed/rejected、pending>24h、running 疑失联、归属不一致、超有效权限；write/merge done 任务生成待复核清单。
- 派复核：dispatch_reviews.py 把待复核派给轮值人（只读）；state.json 记已派/已确认异常防重复。
- 审计落点：audit-log.jsonl（append-only）、latest.md（最近筛查）。
- 节奏：cron xinglian-inspection-daily 每日约 21:30 筛查，无异常静默，有异常/存疑才报星链旁聊。
- 安全审查事件岗：权限升降、对外动作、新 agent 接入时由总协调触发异构复核（事件触发，不常设、无 cron）。
- 值班巡检（脚本）：大盘快照每分钟 cron + 既有看门狗入编此岗，告警进大盘不常驻首屏。
