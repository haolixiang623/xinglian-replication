# 星链组织设计优化方案（草案，待 OWNER 审核）

2026-12-21。OWNER 要求：层级按严格官僚体系重新梳理名称，参考 Anthropic Claude Code 先进做法与顶级技术社区/社交媒体多 agent 组织实践，判断是否补充岗位。
本草案不直接改大盘/注册表/协议，拍板后再落地。

## 0. 冷评估先行：官僚体系对 agent 有没有用

先说不用它的理由（证据在后）：
- 社区共识偏冷：多 agent 组织拟人化（CEO/CTO/员工上组织图）多数是噱头。同模型换角色名不产生真分歧，「拓扑不是智能」；每加一层协调就加一次上下文交接损失与延迟税。Simon Willison 的批评被广泛引用：把 AI 员工放上组织图如同把 Excel 表格放上组织图——组织图回答的是「出事谁负责」，agent 答不了，责任仍在人。
- Anthropic 官方口径同样克制：先找最简单能工作的方案，复杂度只在实测有效时加；多 agent 研究系统比单 agent 强 90.2% 是其内部评测、广度优先研究任务、约 15 倍 token 成本，编码类任务可并行性低、不是默认形状。
- 星链真实规模：4 个办事 agent、1 台机器、日任务量个位数。照搬 MetaGPT/ChatDev 的五六个常设岗位（产品经理/架构师/项目经理/工程师/QA 或 CEO/CPO/CTO/程序员/审查/测试）必然岗位通胀。

但严格命名体系仍有三个真价值（推断，基于星链现状）：
1. **权限与责任可读**：全自主+事后审计后，谁能 write/merge、谁只读、谁负责审计，必须一眼可辨——命名即权限公示。
2. **扩展预留**：多机器、多 agent 时（2 号机、Mac、云 agent），层级命名决定新节点挂哪、向谁汇报，不用每次现编。
3. **调度语言统一**：派活时用岗位名指代职能（「派审查官复核」），比记 agent id 省心，且换底层模型不换岗位。

结论：**层级与命名做严格，岗位数量做克制**。职能岗位以「兼任/轮值/脚本」为主，常设专职只留已有四个办事 agent。

## 1. 现状层级图（2026-12-21 实测口径）

```
OWNER（最高决策：定方向、拍板、花钱/对外/签约确认）
 └─ Muse（总协调：拆活、派活、汇总、审计留痕；云电脑子 agent 亦归此层调度）
     └─ 驿站（1 号机任务队列服务 v0.8：入队/认领/心跳/结果回写，绑回环、key 鉴权）
         ├─ PA Bot / Grok（30 分钟轮询，工作时段；自报 readonly，口径同步未确认）
         ├─ Codex codex-host-a（30 秒轮询；full-access write/merge）
         ├─ Claude Code claude-code-host-a（30 秒轮询；write/merge bypassPermissions）
         └─ Gemini agy gemini-host-a（30 秒轮询；只读工具面，write/merge 无头未实测）
```
治理现状：全部全自主含 merge，逐条审批撤销改事后审计；硬门两道——合并前 checks 全绿，花钱/对外联系/签约须 OWNER 确认。大盘静止优先、打开只加载一次。

对照 Anthropic 模式：星链 = orchestrator-worker（Muse 为 lead/orchestrator，四 agent 为 worker）+ 共享任务队列（近似 Claude Code agent teams 的 shared task list，但 worker 间不直聊、只经驿站与总协调——这是有意的星型拓扑，防 mesh 调试失控）。缺的是 Anthropic 研究系统里那个独立的 CitationAgent 式终审角色，及 evaluator-optimizer 的固定评审环——见第 4 节岗位缺口。

## 2. 拟议层级与命名（两案，推荐 A）

命名原则：层级名表权力来源，岗位名表职能，个体名保留原名（Codex 等）；驿站为 OWNER 选定名，两案均保留，只加正式全称。

### A 案（推荐）：现代参谋体系——决策 / 协调 / 枢纽 / 执行 四层

| 层 | 正式名 | 现任 | 职权 |
|---|---|---|---|
| 一层·决策 | 最高决策人 | OWNER | 定方向与优先级；花钱/对外/签约终审；权限上限升降拍板 |
| 二层·协调 | 总协调（总参谋长） | Muse | 拆活派活、汇总对照、事后审计组织、向 OWNER 汇报；不亲自下场干 1 号机活 |
| 三层·枢纽 | 驿站（调度枢纽） | host-a-agent 服务 | 队列、认领、心跳、留痕；无智能、不做判断，纯基础设施 |
| 四层·执行 | 办事 agent（按职能授衔，见下） | 四 agent | 认领执行、回写结果与决策披露 |

执行层授衔（职能衔，非等级高低；权限另以 readonly/write/merge 标注）：
- Codex —— **首席工程师**（唯一成熟 write/merge 通道，干改文件/提交类活）
- Claude Code —— **审查官**（只读核查与代码审查为主；虽已升 merge，定位仍以审为主，写活为备）
- Gemini agy —— **参议**（异构第二意见、评审对照；慢，只读工具面）
- PA Bot —— **巡查使**（慢速轮询核查、工作时段值守；口径同步前按只读）

扩展规则：新机器 = 新驿站分站（驿站·二号机、驿站·Mac），新 agent 按职能授衔入执行层；同职能多 agent 以机器后缀区分（首席工程师·host-a）。层数封顶四层，禁止在执行层下再设子层级（防延迟税与交接损失，社区实证两层优于三层）。

### B 案：三省六部风（备选，仪式感强、学习成本高）
OWNER=圣裁，Muse=中书省（拟旨拆活）兼门下省（审议审计），驿站=尚书省（执行调度），四 agent 分领工部（Codex）、刑部（Claude Code 审查）、礼部（Gemini 参议）、御史台（PA Bot 巡查）。缺点：与现代工程语境脱节、新成员理解成本高、容易滑向官僚自嗨。不推荐，仅供 OWNER 偏好选择。

## 3. 与全自主 + 事后审计的衔接

- 命名即公示：大盘每节点显示「岗位名 · 个体名 · 权限上限」，全自主下谁动了什么一眼可查。
- 事后审计组织方式：总协调每日/每批汇总审计（append-only 记录已具备），异构评审轮值抽查（见监察岗），OWNER 只看总账与异常。
- 两道硬门不变：checks 全绿才 merge；花钱/对外/签约须 OWNER 确认。业务签核不进星链轻流程（既定边界）。
- PA Bot 口径同步未确认前，巡查使按 readonly 派活，衔名后加「（只读）」标注直至同步确认。

## 4. 岗位缺口分析（逐岗冷评估）

| 候选岗位 | 职责 | 不用它的理由（先行） | 结论与担任方式 |
|---|---|---|---|
| 监察/审计官 | 事后审计抽查、异常任务复核、决策披露质量检查 | 总协调已在做汇总；专设会多一层交接 | **设为轮值岗**：异构评审（Claude Code/Gemini 轮值审 Codex 的活，反之亦然），脚本先筛异常（failed/超时/超权限尝试），人审只看异常。Anthropic CitationAgent 式独立终审是其依据 |
| 评测官 | 任务质量评测、agent 表现度量 | 铸剑门禁与度量三数已覆盖代码侧；任务量小，专职评测是自嗨 | **不设专职**，脚本度量（成功率/耗时/改率）+ 总协调兼任，数据进大盘 |
| 档案/记忆官 | 决策与上下文沉淀、注册表维护 | Muse 记忆系统已在做 | **不设**，总协调兼任 + 文件化留痕（Anthropic context engineering：结构化笔记外置于窗口） |
| 调度官 | 派活路由、负载均衡 | 驿站队列+总协调派活已够；自动路由在个位数任务量下无收益 | **不设**，驿站脚本 + 总协调；任务量过阈值（如日均 >30）再议 |
| 成本核算官 | token/credits 消耗核算与预警 | 中转站看板已有余额与低额提醒 | **不设**，脚本看板；只补「按 agent 分摊消耗」一列即可 |
| 安全审查官 | 权限变更审查、敏感操作复核 | 两道硬门已覆盖最高风险；常设安全岗易变橡皮图章 | **设为事件岗**：仅权限升降、对外动作、新 agent 接入时触发异构复核，不常设 |
| 值班巡检 | 心跳失联、队列积压、登录态失效告警 | 已有看门狗与巡检 cron 在跑 | **脚本岗**（已有），命名入编「值班巡检（脚本）」，告警进大盘不常驻首屏 |
| 产品经理/架构师（MetaGPT 式） | 需求转 PRD、系统设计 | OWNER 本人即产品与架构决策者；agent 拟 PRD 只在铸剑需求五步内按需生成 | **不设常设**，按任务临时组队（orchestrator 动态组队优于静态 SOP 流水线，社区与 Anthropic 均支持动态） |

净增：轮值监察 1 岗、事件安全审查 1 岗、脚本值班入编；其余明确不设。常设编制仍为四 agent，不扩编。

## 5. 大盘展示调整建议（静止优先不变）

- 节点标题改「岗位名」为主、「个体名 · 权限」为副（如 首席工程师 / Codex · merge）。
- 层级图四层标注（一层决策→四层执行），驿站标注「调度枢纽」。
- 审计/监察记录仍点节点查看、不常驻首屏；打开只加载一次、不自动更新的规矩不动。
- 手机首屏办事层可见性残余（12-19 记录）与本次改名一并处理：压缩上部高度，四执行节点首屏可见。

## 6. 分阶段落地与待拍板项

阶段一（拍板后即做，纯命名）：注册表与 agents.json 加岗位名字段、大盘标题改版、协议文档加组织章节；不动权限与队列逻辑。
阶段二：监察轮值与异常筛选脚本、成本按 agent 分摊列、值班巡检入编展示。
阶段三（任务量或机器数增长后）：多驿站分站命名落地、调度自动化评估。

待 OWNER 拍板：
1. 命名选 A 案（现代参谋体系）还是 B 案（三省六部风）？
2. 四个授衔名（首席工程师/审查官/参议/巡查使）是否合意，或改名？
3. 监察轮值岗是否设立（异构互审+脚本筛异常）？
4. 大盘改名改版是否与手机首屏压缩一并做？

## 来源清单（厂商口径/社区实践/推断已标注）

厂商口径（Anthropic 官方）：
- Building effective agents（2024-12）：五种 workflow 模式（prompt chaining/routing/parallelization/orchestrator-workers/evaluator-optimizer），先简单后复杂。https://www.anthropic.com/engineering/building-effective-agents
- How we built our multi-agent research system（2025-06）：LeadResearcher + 并行 subagents + CitationAgent，内部评测 +90.2%、约 15 倍 token，编码任务并行性低。https://www.anthropic.com/engineering/multi-agent-research-system
- Effective context engineering for AI agents（2025-09）：最小高信号 token 集、compaction/结构化笔记/subagent 隔离。https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents
- Claude Code subagents/agent teams 文档口径：subagent 隔离上下文只回摘要；agent teams 共享任务表+邮箱、实验性默认关、token 消耗显著更高（经社区转述核对，见下）。

学术/开源实践：
- MetaGPT（ICLR 2024）：SOP 五角色（产品经理/架构师/项目经理/工程师/QA）流水线，结构化文档交接。https://proceedings.iclr.cc/paper_files/paper/2024/file/6507b115562bb0a305f1958ccc87355a-Paper-Conference.pdf
- ChatDev：CEO/CPO/CTO/程序员/审查/测试六角色 chat chain，审查-程序员对话实测能抓缺陷。https://github.com/jeffma8888/agent-foundry/blob/HEAD/docs/research/multi-agent-org-patterns.md
- CrewAI（role/goal/backstory，hierarchical manager 派活）/AutoGen（GroupChat manager 选发言者）：角色可自定义，近年默认收紧 delegation 防失控闲聊。同上链接。

社区冷评估（Hacker News 语境与技术博客）：
- 过度编排反模式：交接上下文损失常大于协调收益，「shipping your org chart」批评。https://agentpatterns.ai/anti-patterns/prefer-simplest-agent-architecture/
- 同模型换角色名不产生真分歧，真价值来自分工于模型/上下文/工具/激励差异；层级延迟税，两层优于三层。https://www.asjsr.org/blogs/most-multi-agent-systems-are-one-agent-in-a-costume/
- Simon Willison 对 AI 员工上组织图的批评（组织图=责任图，agent 不能担责）；Karpathy autonomy slider 与「agent 还不是可雇来放任的员工」。https://simonwillison.net/tags/agent-definitions/
- Claude Code orchestrator 社区整理（subagents/agent teams/dynamic workflows 三机制对照）。https://readwalk.app/claude/orchestrator

推断部分：第 0 节三点真价值、授衔命名、岗位取舍与阈值，均为基于星链现状的推断，未经实测，待 OWNER 拍板后以运行数据验证。
