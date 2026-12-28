# 星链（Xinglian）

跨厂商、跨机器的 agent 调度与治理层：决策者拍板、总协调拆单验收、驿站排队留痕、执行层认领回写。

**本仓为星链主仓，后续迭代在此进行**（2026-12-28 起）。原私有仓只作历史备份，不再迭代。

## 结构

- `station/` — 驿站运行代码（Docker，只绑回环，共享 key 鉴权）。
- `wrappers/` — 各执行官 wrapper 源码（Codex / Claude Code / Gemini agy / Grok Build / OpenCode / WorkBuddy 等）。
- `board/` + `board-frontend/` — 星盘大盘抓取脚本、数据契约与参考前端。
- `inspection/` — 监察轮值筛查与复核派单。
- `promotion/` — 晋升机制指标脚本（台账用 example，真实台账不入仓）。
- `health/` — 通道健康台账、长任务盯守、陈旧单回收。
- `tools/` — 任务清理、常驻隧道 unit。
- `config/` — registry / agents 脱敏模板与 env 示例。
- `docs/` — 协议、部署、组织设计、全自主口径、事故复盘。
- `SECRETS.md` — 密钥生成与存放规矩。

## 迭代规矩

- **密钥永不入仓**：key、token、auth.json、.env、私钥、授权码一律不提交；配置走环境变量或本地文件（见 `config/env.example`），入仓前全量密钥扫描零命中才 push。
- 个人域名、账号、机器标识用占位（`example.com` / `host-a` / `host-b` / `OWNER`），部署时本地替换，不回写真实值。
- 运行数据不入仓：任务、快照、台账、审计日志只留本地。
- 合并前 checks 全绿；花钱、对外联系、签约须决策者确认。
- 协作者可提交 PR；改动同步更新 docs 与复刻说明。

## 复刻入口

从零搭建见本 README 结构与 `docs/` 部署文档、`SECRETS.md`、`config/` 模板；星盘重建见 `board-frontend/README.md`。
