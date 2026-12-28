# 星链职位空缺/补位机制（2026-12-29 Theo 批准）

通俗说：星球坏了，活自动绕开它；关键职位空了，系统提名谁补位，但换人上任必须 Theo 点头；星球修好了，自动恢复接活。

## 本次职位变动（Theo 2026-12-29 批准）
- 参议：gemini-host-a 由副参议升参议（L3 裁决唯一席，只接 readonly）；副参议空缺待补。
- 首席工程师：agy2-host-a 正式接任（原 codex-host-a 随 ChatGPT 到期下线）。
- 副首席工程师：agy3-host-a 定名转正（拟名报备）。
- 外援工程师：wb-host-a 定名转正（拟名报备，补充通道勿高频主力）。
- Codex 三席（codex-host-a/codex2-host-a/codex-host-b）下线保留，续订探活后一键恢复接活；职位已被接任的，复位提议 Theo 审核，不自动夺位。

## 机制四条
1. **通道不可用自动禁派**：订阅到期/服务停用/证书不稳/额度耗尽确认后，`role_vacancy_check.py --offline <id> --reason <状态>` 写注册表+大盘 `dispatchable=false/status=offline`，派活层（xinglian_dispatch.py）立即拦截，在途单核远端后由 guard 改派可用席位。
2. **职位空缺检测**：注册表 `key_posts` 定义关键职位（首席/参议/副首席/审查官/副总）现任与 succession 补位顺序；脚本无参运行输出空缺清单，有空缺退出码 2。建议接入每日监察/盯守轮次，空缺才报。
3. **补位提议、Theo 审核**：脚本按 succession 提议首个可派候选；晋升/补位/对调/定名一律 Muse 提议、Theo 批准后才改 `role_title` 与大盘，绝不自动生效（与晋升机制铁律一致）。无候选时明说须新接入或恢复通道。
4. **恢复自动复位**：通道恢复先探活验通（ping 真调用 done 带三行），再 `--online <id>` 自动复位可派状态并同步大盘；原职位未被接任的官职一并复位，已被接任的只生成复位提议。

## 大盘显示
下线席位官职带「（已下线）」、subtitle 标注原因；补位转正后官职/subtitle/duty 同步 agents.json，快照刷新即显示。职位变动记注册表 `role_changes` 留痕。

## 现存空缺（2026-12-29）
副参议空缺（参议升正后无副职，L3 单席）；审查官 claude-code-host-a 中转停用禁派中，监察轮值已改参议→首席→副总。两者补位等 Theo 定（恢复中转/新评审席）。

## 最小骨架（2026-12-29 确认）
只维持最小运行骨架，视情况扩展；异构评审只剩参议一家、L3 单席为已知风险，确认接受。
- **核心四席（skeleton_tier=core）**：参议 gemini-host-a（L3 评审裁决，只读）、首席 agy2-host-a（L1/L2 主力施工）、副首席 agy3-host-a（L1/L2 并行施工）、外援 wb-host-a（L0 批量+补位）。
- **保留不占骨架**：应急三位 gemini2/3/4-host-b 批量保留（reserve-batch）；Grok 双位 grok-build-host-a/grok-build2-host-a 观察（observe，不派关键单）；攻坚 agy-host-b 证书治本后启用（pending-fix）。
- **下线保留（offline-retained）**：Codex 三席、中转四位、审查官；标记下线禁派，恢复探活后一键复位。
- **空缺不补（vacant_no_fill）**：副参议、审查官；key_posts 标 vacant_no_fill，空缺检查不报警、不提议补位。
- **扩展规则**：通道恢复或活量上来再按本机制提议扩展，补位/晋升/定名须审核；注册表顶层 `skeleton` 与每席 `skeleton_tier` 为机器可读标记，大盘同步 skeleton_tier。
