# 星链全自主口径（2026-12-21 OWNER 拍板）

OWNER 2026-12-21 拍板：agent 全部全自主，包括合并（选项「全部全自主，包括合并」）。

- 驿站 `XINGLIAN_MAX_PERMISSION=merge`（1 号机 run-agent.cmd），health 实测 max_permission=merge；write/merge 直接 pending，不再逐条大盘批准；awaiting_approval 仅派发方显式 requires_approval。
- Codex wrapper：上限 merge，write/merge 走 danger-full-access，逐条批准闸门已删。
- Claude Code wrapper：上限 merge，write/merge 用 bypassPermissions 全工具；readonly 仍 plan+只读工具。
- Gemini(agy) wrapper：上限 merge，write/merge 去 plan/sandbox（agy 无头写模式未实测）。
- PA Bot：注册表/大盘口径已同步 merge，但其自身会话口径（readonly 自报）未代改，须 OWNER 在其会话内同步才算真全自主。
- 保留：合并前 checks 全绿门禁、任务审计留痕；花钱/对外联系/签约仍须 OWNER 确认。
- 协议 §16 v0.8 已写入 xinglian-protocol-20261217.md；registry 与大盘 agents.json 同步 merge，快照 2026-12-21 09:18 刷新 awaiting_approval=0。
- 记忆文件为只读，未直接改 MEMORY.md；请主 agent 把本口径记入记忆，取代此前「Codex write 逐条批准、merge 不开放、Claude/Gemini 只读升 write 须单独批准」。
