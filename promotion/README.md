# 星链晋升机制（OWNER 2026-12-25 批准建立）

通俗说：谁干得好、意见常被采纳，谁就该升正职；但升降不能靠印象，要有账本和数字，
而且**Muse 只能提议、附指标证据，晋升/降职/对调必须 OWNER 审核批准后才改注册表与大盘，绝不自动生效**（铁律）。

首例：2026-12-25 OWNER 决定参议/副参议对调——codex2-host-a 副参议→参议、gemini-host-a 参议→副参议，
理由「副参议近期多次被采纳」（定性依据，未编造历史采纳条数；台账自机制建立起记）。

## 适用范围

- 正副对：首席工程师/副总工程师、参议/副参议。副职达标可提议对调晋升，正职连续不达标可提议降职对调。
- 无正副的岗位（审查官、机动工程师）：指标同样统计，可提议授衔调整（如增设正副、改职能定位），同样须 OWNER 审核。
- 晋升只动官职与排序，不自动改权限上限与 dispatch_tier（派活优先级/额度节制另行由 OWNER 定；
  如参议 codex2 仍 strong_review 节制 astra 额度，副参议 gemini 仍 heterogeneous_review）。

## 考核指标（口径）

窗口：近 14 天为主，累计为辅。数据源：大盘 snapshot 任务（驿站 API 窗口 200 条）+ 采纳台账。

### 1. 任务采纳率
- 定义：评审/建议类任务结论被采纳的程度 =（adopted×1 + partial×0.5 + rejected×0）/ 已判定结论数。
- 判定必须有 OWNER 或总协调 Muse 的明确记录，逐条写入采纳台账 `adoption-ledger.jsonl`，不凭印象、不事后追认编数。
- 样本数 = 已判定结论数；样本 <5 标注「样本不足」，不作提议依据。

### 2. 任务成功率
- 定义：done /（done + failed + rejected），按任务归属 agent（claimed_by 优先，其次 target_agent）统计终态任务。
- wrapper 超时 failed 但已有后续切片/重试 done 覆盖的，在台账标 `covered: true` 后剔除分母，避免误伤
  （超时不等于没干活）；未标 covered 的 failed 照常计入。rejected 中属改派撤销类同样可标 covered 剔除，须写明理由。

### 3. 任务返工率
- 定义：需重试/改派/复核存疑后重做/结论被推翻的任务数 / done 数。
- 计数 = 台账 `rework: true` 标记 + 脚本近似识别的「failed 后同题重试」（标题相似度匹配，见 metrics.py 注释）。
  近似口径有误报/漏报，只作提议参考，提议时须人工核对返工清单。

### 辅助指标（只作提议说明，不单独决定）
- 平均耗时（done 任务 duration_sec 均值）；额度成本档（dispatch_tier 与模型档位，如 astra 高消耗须节制）。

## 采纳台账

文件 `adoption-ledger.jsonl`，一行一条 JSON：
`{"date","agent_id","task_id","verdict": adopted|partial|rejected,"decided_by": OWNER|Muse,"note"}`
可选标记：`"covered": true`（成功率分母剔除）、`"rework": true`（返工计数）、`"event": "role_change"`（官职变更事件，不计采纳样本）。
谁判定谁记：OWNER 拍板采纳某 agent 结论、或 Muse 汇总采纳时，当场记一条。

## 提议门槛

同时满足才可提议（窗口 14 天）：
- 样本：该 agent 已判定采纳样本 ≥5，且任务样本（终态）≥10；正职对照同样需样本达标才比采纳率差。
- 副职晋升对调：采纳率 ≥70% 且高于正职 15 个百分点以上、成功率 ≥85%、返工率 ≤15%。
- 正职降职：连续两个评估窗不达标（采纳率 <50% 或成功率 <75% 或返工率 >25%，且样本达标）可提议降职对调。
- 冷却期：同一正副对对调后 14 天内不再提议反向对调，防频繁翻转。
- 样本不足不提议，只在评估输出中标注缺口（差多少采纳样本/任务样本）。

## 评估节奏

- 每周一上午（Asia/Shanghai）cron `xinglian-promotion-weekly` 跑 `metrics.py`：
  无达标提议则静默不打扰；达标才向星链旁聊发提议（指标表 + 建议 + 返工/采纳证据清单），等 OWNER 审核。
- OWNER 批准后才执行对调：同步 registry/agents.json/监察轮值岗位名/cron 正文/记忆，刷新大盘快照对账，
  并在台账记 role_change 事件。OWNER 否决则记录否决、进入冷却期，不反复提。

## 文件

- `README.md` 本机制；`adoption-ledger.jsonl` 采纳台账；`metrics.py` 指标脚本
  （`python3 metrics.py` 输出六位近 14 天与累计指标及正副对达标判定；`--json` 机器可读）。
