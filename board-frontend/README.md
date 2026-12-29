# 星盘前端（脱敏复刻）

## 导出缺口（如实记录）

原星盘是 Muse 空间（fullstack web artifact，slug `xing-lian-kan-ban-da-pan`），
其行为（服务端抓取、定时刷新、空间存储）不在页面文件内，平台不支持导出为单个 HTML，
源码也无法通过 artifact 工具直接读取。因此本目录**不是原前端源码导出**，而是：

1. 数据契约（快照 schema，见下）——原前端与数据层之间的接口，复刻者照此对接即可；
2. 一份可运行的脱敏参考实现 `index.html`——单文件、零依赖，读同目录 `snapshot.json`
   渲染星盘（决策者居顶、总协调、驿站枢纽、执行官星球、忙/闲/失联状态环、任务流水），
   视觉为参考级，不等同原空间的漂浮星球动效与宇宙穿梭背景；
3. 部署说明（见下）。

复刻者的 Muse 若在 Muse 环境内，建议把本目录交给它作为规格，在自己的空间里重建完整版
（服务端抓取 + 定时刷新 + 局部更新不整页刷）；若不在 Muse 环境，用参考实现 + 定时抓快照即可。

## 数据契约：snapshot.json

由数据层 `../../board/fetch_snapshot.py` 生成（经 SSH 隧道抓驿站，脱敏后落盘）。
顶层字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `fetched_at` | string | 快照抓取时间（ISO 8601，带时区） |
| `fetch_ms` | int | 本次抓取耗时毫秒 |
| `fetch_path` | string | 抓取路径（常驻隧道/冷隧道回退） |
| `health` | object | 驿站 `/health` 摘要 |
| `capabilities` | object | 驿站 `/capabilities` 摘要 |
| `coordinator` | object | 总协调节点展示字段 |
| `agents` | array | 执行官数组，字段见下 |
| `tasks` | array | 最近任务（默认 200 条，summary 裁剪，不含 instruction/context/结果全文） |
| `inspection` | object | 最近一次监察筛查摘要 |

`agents[]` 关键字段：`id`、`name`/`display_name`（职位·等级·机器）、`short_role`、`task_level`、`level_badge_color`（L3金gold/L2青cyan/L1蓝blue/L0灰gray）、`machine_label`、`role_title`、`station`/`station_name`/`station_hue`、
`model_display`、`duty`、`dispatch_tier`、`agent_state`（`busy`/`idle`/`lost`）、
`running_count`、`tasks_today`、`failed_today`、`last_activity_at`、`last_heartbeat_at`。

状态判定口径（数据层计算，前端只认 `agent_state`）：
`busy` = 有 running 且心跳新鲜；`lost` = running 心跳超 10 分钟，或超 24 小时无任何活动；
其余 `idle`。闲置无心跳不算失联（早期版本误报过，勿回退）。

`tasks[]` 关键字段：`task_id`、`title`、`status`（pending/running/done/failed/rejected）、
`target_agent`、`claimed_by`、`permission`、`created_at`、`claimed_at`、`heartbeat_at`、
`duration_sec`、`result_excerpt`（结果首行截断 120 字）、`error`（截断 300 字）。

示例见 `snapshot.example.json`（全部占位假数据）。

## 部署方式

### 方式 A：单文件参考实现（最快）
1. 把 `index.html` 与数据层生成的 `snapshot.json` 放同一目录；
2. 起任意静态服务，如 `python3 -m http.server 8080`，浏览器打开即可；
3. 数据层定时重跑抓快照（建议白天每 5 分钟、夜间暂停），页面手动刷新按钮重新拉取快照；
   拉取失败时保留旧画面并明示「刷新失败 · 旧 HH:mm」，不拿缓存冒充真数据。

### 方式 B：Muse 空间重建（完整版）
把本 README 的数据契约 + 参考实现交给复刻者的 Muse，要求：
星盘布局（决策者居顶最大、总协调次之、驿站枢纽、执行官按驿站分区漂浮）、
按客户端分色系、状态环忙青/闲绿/失联琥珀虚线、任务流水/异常监察默认小圆点计数展开、
顶部一行（状态点 +「星链在线」+ 刷新按钮）、内容层局部更新不闪不位移、
手动刷新同步真抓取、手机首屏不挤。服务端抓取复用 `../../board/fetch_snapshot.py` 的口径。

## 脱敏说明

本目录无域名、无 key、无个人数据；`snapshot.example.json` 为虚构占位。
真实 `snapshot.json` 是运行数据，不入仓（见仓根 `.gitignore` 口径）。
