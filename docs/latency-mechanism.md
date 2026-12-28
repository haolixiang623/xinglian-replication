# 星链时延/稳定性机制（Theo 2026-12-29 定）

时延是重要指标，超阈值及时标记和上报，不靠人盯。

## 阈值（Theo 按推荐确认）

| 指标 | 口径 | 阈值 | 标记 |
|---|---|---|---|
| 小单耗时 | ping/探活/小单标题，或 readonly 且 L0/L1；近 7 天 done 中位 | >120 秒（样本≥3） | slow 慢通道 |
| 成功率 | 近 7 天终态 done 占比 | <50%（样本≥5） | unstable 不稳定 |

样本不足不判（健康色 gray），不编造。

## 触发动作

1. **大盘健康点变色**：绿=达标、黄=单项触发、红=双项触发或已降级、灰=样本不足。
   `latency_watch.py` 产出 `latency_status.json`，大盘抓取合并进快照
   （health_color/latency_flags/degraded/small_median_sec/success_rate_7d），
   agents.json 同步。
2. **上报**：新触发/降级/解除才报（state 去重，恢复后重新武装）；
   夜间 23:00–07:00 只记录攒报、早上汇总。
3. **连续 3 天自动降级**：连续 3 个自然日当日命中（当日样本足够），
   注册表 `degraded=true`，dispatch 禁派关键单（L2/L3 或 merge），
   L0/L1 小单仍可派（给恢复留样本）；近 7 天双指标达标自动解除。

## 接线

- 每小时 cron `xinglian-health-ledger`：先跑 health_ledger.py 增量台账，
  再跑 latency_watch.py；exit 2 = 有新触发需上报。
- 台账记录新增 permission/task_level 字段，小单口径逐步从标题识别
  过渡到分级识别。
- 与既有机制关系：慢通道观察（slow-observe）是人工标记，本机制是
  自动标记+降级；禁派（dispatchable=false）仍优先于降级。

## 首跑实证（2026-12-29 06:08）

13 位标 unstable（多为已禁派中转/审查官与应急三位，成功率 3.7%–48%）；
Grok 双位小单中位 52s/82.5s（修复后 ping 58–73s），未触发 slow，
但成功率 40%/43% 标 unstable；连续触发最高 2 天，暂无降级。
