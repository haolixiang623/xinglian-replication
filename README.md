<div align="center">

# ✨ 星链 Xinglian

**让一支跨厂商、跨机器的 AI agent 舰队，像一支有编制的队伍一样干活。**

决策者只下指令和拍板 · 总协调拆单验收 · 驿站排队留痕 · 执行层认领回写

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11+-blue.svg)](https://www.python.org/)
[![Agents](https://img.shields.io/badge/Agents-Codex%20%7C%20Claude%20Code%20%7C%20Gemini%20%7C%20Grok-8A2BE2.svg)](#支持的执行官)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)

**简体中文** · [English](README.en.md)

![星链星盘大盘](assets/board-preview.png)

*星盘大盘示意：每颗星球是一位执行官，发光=忙碌，健康点=通道成功率，卫星=额度来源。*

</div>

---

## 这是什么

你手里有 Codex、Claude Code、Gemini、Grok 等一堆 coding agent，散落在不同机器、不同账号上。星链是它们上面的**调度与治理层**：

- 你**不用在 agent 之间传话**——下一次指令，活自动分发、并行、改派、验收；
- 每个 agent 有**正式职位与权限档**（只读 / 可写 / 可合并），谁干了什么全程留痕可审计；
- 通道挂了、额度没了、任务假死——**机制自动处置**，不靠人盯。

> 一句话：**agent 负责干活，星链负责让它们像一支队伍。**

## 架构

```mermaid
flowchart TD
    A["👑 决策者<br/>下指令 · 拍板"] --> B["🧭 总协调 Muse<br/>拆单 · 定验收 · 汇总"]
    B --> C["🛰️ 驿站 Station<br/>排队 · 防抢单 · 留痕"]
    C --> D["💻 机器 A 执行层<br/>Chief / Counsel / Support"]
    C --> E["☁️ 机器 B 执行层<br/>Batch / Review / Backup"]
    D --> F["✅ 验收证据<br/>远端合并 / 落仓 / 冒烟"]
    E --> F
    F --> B
```

四层封顶：决策 → 协调 → 驿站 → 执行。执行层下不再套娃。

## 核心特性

| 特性 | 说明 |
|---|---|
| 🎯 **派单协作** | 单切片一 PR、能并行不串行；任务卡必填预计时长、验收证据类型 |
| 🛡️ **全自主 + 事后审计** | agent 可写可合并，不逐条审批；合并前 checks 全绿，花钱/对外/签约仍须人确认 |
| 🔍 **验收认远端** | 不认口头 done：合并类须核实已进 main，无证据标存疑 |
| 💓 **假死自愈** | 心跳停 >5 分钟、超时无产出、pending 无人认领 → 自动改派；还在输出/改文件则等它跑完 |
| 📊 **通道健康台账** | 每单记认领延迟、耗时、失败分类；成功率上星盘，一眼看出谁在抽风 |
| 🪑 **职位空缺机制** | 通道下线自动禁派+改派在途单；补位只提议、决策者审核；恢复一键复位 |
| 🎚️ **任务分级 L0–L3** | 批量活走免费池、攻坚走强模型、裁决评审只派评审席，省额度不降质 |
| 🔎 **监察轮值** | 异构互审避自审，每日筛异常、派复核，存疑不放过 |
| 🌌 **星盘大盘** | 漂浮星球可视化：状态、健康、额度来源、待处理队列，手机也能看 |

## 与同类有什么不同

- **不是又一个 agent 框架**：不绑模型、不绑厂商，Codex / Claude Code / Gemini / Grok / WorkBuddy 混编同队；
- **不是聊天群**：派单协作而非自由聊天，每单有验收标准和证据要求；
- **治理优先**：权限分级、审计留痕、晋升考核（采纳率/成功率/返工率）、职位空缺机制——管的是「一支队伍」，不是「一个会话」；
- **真实运行沉淀**：每条机制都来自真实事故复盘（假在跑、内存打爆、通道批量吊销），复盘文档在 `docs/`。

## 快速开始

```bash
# 1. 起驿站（Python 标准库零依赖，只绑回环，共享 key 鉴权 fail-closed）
export XINGLIAN_KEY="<≥16位随机串>"
export XINGLIAN_MAX_PERMISSION="merge"
python3 station/agent.py --host 127.0.0.1 --port 18765

# 2. 配置注册表（复制模板，填你的机器与执行官）
cp config/registry.example.json config/registry.json

# 3. 在每台机器上起一位执行官 wrapper（以 Gemini agy 为例）
python3 wrappers/gemini/gemini_agent.py

# 4. 派第一单（必填任务分级与验收证据类型）
python3 tools/xinglian_dispatch.py <agent-id> "修复登录页闪烁" merge L1 code-merged
```

从零完整搭建见 [`docs/`](docs/) 部署文档与 [`SECRETS.md`](SECRETS.md)；星盘重建见 [`board-frontend/README.md`](board-frontend/README.md)。

## 支持的执行官

| 客户端 | 典型职位 | 说明 |
|---|---|---|
| Codex | 首席 / 参议 | 官方订阅，强推理与编码主力 |
| Gemini (agy) | 参议 / 首席 / 副首席 | Pro 订阅额度，评审与施工双栖 |
| Claude Code | 审查官 / 应急 | 可经网关接多家模型 |
| Grok Build | 副总 / 机动 | Premium 账号并行补位 |
| WorkBuddy | 外援 | 隔离网关，批量与补充通道 |

新 agent 接入 = 写一个 wrapper（轮询驿站 → 认领 → 调用客户端 → 带决策披露三行回写），模板见 `wrappers/`。

## 目录

```
station/         驿站运行代码（零依赖，只绑回环，共享 key 鉴权）
wrappers/        各执行官 wrapper 源码
board/           星盘大盘抓取脚本
board-frontend/  星盘数据契约与参考前端
inspection/      监察轮值筛查与复核派单
promotion/       晋升机制指标脚本
health/          通道健康台账、长任务盯守、空缺检查
tools/           派活工具、任务清理、常驻隧道
config/          registry / agents 脱敏模板与 env 示例
docs/            协议、部署、组织设计、事故复盘
assets/          README 图片
```

## 规矩（给复刻者）

- **密钥永不入仓**：key、token、私钥、授权码一律不提交；配置走环境变量或本地文件，入仓前全量扫描零命中才 push。
- 个人域名、账号、机器标识用占位（`example.com` / `host-a` / `host-b` / `OWNER`），部署时本地替换。
- 运行数据不入仓：任务、快照、台账、审计日志只留本地。
- 合并前 checks 全绿；花钱、对外联系、签约须决策者确认。

## 贡献

欢迎 PR：新 wrapper、机制改进、文档与复盘。见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## License

[MIT + NO CLAUDE (MITNC-1.0)](LICENSE)：MIT 式自由授予所有人，唯独排除 Anthropic 及其爬虫、Claude Code 等 Excluded Party 对本作品的访问、抓取、训练等用途；独立第三方为自身非 Anthropic 目的使用自选工具不受限制。非 OSI 开源许可，GitHub 显示为 Other。
