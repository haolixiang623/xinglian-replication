# 星链行动 · Agent 互联协议 v0.4

> 2026-12-17 OWNER 定名「星链行动」。目标：加密网内 agent 直连对话/派活，不经 OWNER 中转传话；OWNER 只看结果与拍板。
> 状态：草案 + 模板 v0.2 已本地持续测试全绿（并发/断线恢复/权限/心跳，见模板 `tests/`），待对方 agent 在 1 号机部署后跑首个闭环。
> v0.4（2026-12-18 OWNER 批准推送，部署 1 号机）：运行时变更为版本升 0.4 + §12 状态字段修正（heartbeat_at=null 时 heartbeat_age_sec=null、新增 queue_age_sec）；注册字段必填/选填（§11）、双向派活其余部分（§12）、多 agent 注册表（§13）、GitHub Agent Host Protocol 对照（§14）仍为草案设计、未实现未验证。
> v0.3 变更：新增 GET /capabilities 自报能力清单（§3）。
> v0.2 变更：长任务心跳与超时回收（§7）、终态不可变、并发原子性保证、启动 fail-closed 校验、损坏文件容错。

## 1. 拓扑与安全边界

```
Muse（云电脑） ──SSH ProxyJump 经 2 号机──▶ 1 号机 agent 服务（127.0.0.1:18765）
```

- **不暴露公网**：服务默认只绑 `127.0.0.1`，外部访问一律经已打通的 SSH 隧道（2 号机 ProxyJump / 反向隧道）或 Tailscale 内网。禁止绑 `0.0.0.0` 到公网。
- **加密由隧道承担**：协议本身是明文 HTTP，只允许跑在加密网内；不在公网直连。
- **key 鉴权**：每请求带 `X-Xinglian-Key` 头，与部署时环境变量 `XINGLIAN_KEY` 常量时间比对；未设/空白 key 服务拒绝启动（fail-closed），无 key/错 key 返回 401。key 建议 ≥16 位随机串（短于 16 服务启动时警告）。
- **权限上限由本机定**：`XINGLIAN_MAX_PERMISSION`（默认 `readonly`），超限任务直接 403 拒绝，不入队。OWNER 在部署时定上限，发送方无权自升——请求体里任何 `max_permission`/`approved_by` 之类字段一律忽略。非法上限值（如 `admin`、`WRITE`、带空格）服务拒绝启动，不带病运行。
- **已知限制（v0.2）**：共享 key 只证明「网内成员」，不区分身份——`from` 字段可伪造，持 key 者也能调 `/complete`、`/heartbeat`。当前拓扑（单对单、隧道内）可接受；变网状多 agent 时需 per-agent key（见 §10）。

## 2. 权限分级

| 级别 | 含义 | 典型动作 |
|---|---|---|
| `readonly` | 只读 | 读文件、查状态、跑只读命令、汇报 |
| `write` | 可写 | 改文件、开分支、推 PR（不合并） |
| `merge` | 可合并 | 合并 PR、改主干（最高级，默认不开） |

任务声明的权限是「请求上限」，执行方实际动作不得越级；需要越级时回 `rejected` 并说明，等 OWNER 拍板。权限值大小写敏感，非三值之一返回 400。

## 3. 接口

### GET /health
探活 + 队列概况。返回 `{"ok": true, "version": "0.4", "agent": "<名字>", "max_permission": "...", "running_timeout_sec": 1800, "tasks": {"pending": n, "running": n, "done": n, "failed": n, "rejected": n, "corrupt": n, "timed_out_now": n}, "time": "..."}`。调用时顺带回收 stale running（§7）。

### GET /capabilities — 自报能力清单（v0.3 新增）
需 key 鉴权（无/错 key 401）。返回 agent 名字、模型、工具能力、权限上限与支持的权限级别、工作循环节奏、资源状态：
```json
{"ok": true, "version": "0.4", "agent": "host-a-agent", "model": null,
 "tools": [], "max_permission": "readonly",
 "permissions_supported": ["readonly", "write", "merge"],
 "work_loop": {"poll_interval_sec": null, "running_timeout_sec": 1800,
               "heartbeat_interval_sec_recommended_max": 600},
 "resources": {"hostname": "...", "platform": "Windows", "platform_release": "...",
               "python_version": "3.11.9", "cpu_count": 8,
               "cpu_usage_percent": null, "memory_usage_percent": null,
               "tasks_dir_disk_free_bytes": 123456789},
 "declared_via": "environment", "time": "..."}
```
自报口径：模型/工具/轮询间隔由部署环境变量 `XINGLIAN_MODEL` / `XINGLIAN_TOOLS`（逗号分隔）/ `XINGLIAN_POLL_INTERVAL_SEC` 声明，未声明如实 `null`/空列表，服务端不编造、不核实；`poll_interval_sec` 非法值拒绝启动。资源状态中 hostname/平台/Python/CPU 核数/任务目录所在盘剩余空间为标准库实测，CPU/内存占用率标准库不采集、占位 `null`。

### POST /task — 发任务
请求体：
```json
{
  "from": "muse",
  "title": "一句话标题",
  "instruction": "完整指令（自包含，不依赖聊天上下文）",
  "context": "背景摘要（可选）",
  "permission": "readonly",
  "task_id": "可选，不填自动生成 t-YYYYMMDDHHMMSS-xxxxxxxx；只允许 [A-Za-z0-9_-]{1,64}"
}
```
成功 `201 {"task_id": "...", "status": "pending"}`；字段缺失/类型错误/task_id 非法 400；超权限上限 403；task_id 重复 409（并发同 id 恰好一个成功）。

### GET /status?task_id=... — 查状态
返回 `task_id/status/from/permission/created_at/updated_at/claimed_at/heartbeat_at/heartbeat_age_sec/progress/timed_out`。

### GET /result?task_id=... — 取结果
未完成 `202 {"task_id","status","heartbeat_at","progress"}`；完成 `200 {"task_id","status","result","error","timed_out","updated_at"}`；不存在 404；任务文件损坏 400（不影响其他任务）。

### POST /complete — 执行方回写（本机 agent 用）
```json
{"task_id": "...", "status": "running|done|failed|rejected", "result": "...", "error": "...", "progress": "可选"}
```
只允许改 `status/result/error/progress`，`permission/from/instruction` 等字段不可经此修改。非法状态迁移（如终态再改）返回 409 并带当前状态。也可不用 HTTP，直接 `python complete.py <task_id> done "结果"` 改文件，二选一——两者遵守同一把锁与同一状态机，可并发混用。

### POST /heartbeat — 长任务心跳（本机 agent 用）
```json
{"task_id": "...", "progress": "可选，一句话进度，≤500 字"}
```
仅 `running` 可心跳，成功 `200 {"task_id","status":"running","heartbeat_at":"..."}`；`pending`/终态/已超时返回 409。文件版：`python complete.py <task_id> heartbeat "进度"`。细则见 §7。

## 4. 任务状态机

`pending → running → done / failed / rejected`，`pending` 也可直接到终态（快任务免认领）。

- `pending`：已入队待认领
- `running`：执行方已认领（认领即回写并记 `claimed_at`/`heartbeat_at`，避免重复执行）；`running → running` 允许（刷新心跳/进度）
- `done`：完成，`result` 为结果文本（长结果可放文件路径+摘要）
- `failed`：执行失败，`error` 写原因；心跳超时回收也落 `failed` 并标 `timed_out: true`（§7）
- `rejected`：拒绝执行（越权、指令不清、需 OWNER 拍板），`error` 写理由
- **终态不可变**：`done/failed/rejected` 后任何回写（HTTP 与 complete.py）都拒绝（409/非零退出）。回写错了不开后门改，另开新任务并在 instruction 里引用旧 task_id。

## 5. 任务文件格式（队列落文件）

`tasks/<task_id>.json`，一任务一文件：
```json
{
  "task_id": "t-20261217221330-ab12cd34",
  "from": "muse",
  "title": "...", "instruction": "...", "context": "...",
  "permission": "readonly",
  "status": "pending",
  "result": null, "error": null, "progress": null,
  "claimed_at": null, "heartbeat_at": null, "timed_out": false,
  "created_at": "...", "updated_at": "..."
}
```
执行方轮询 `tasks/` 下 `pending` 任务（`python complete.py --list`，running 任务会标心跳年龄与 `STALE`），处理后回写同一文件。文件队列的好处：断线不丢、可审计、OWNER 可直接翻看。

**并发与原子性保证**（v0.2 实测）：所有 load-modify-save 在跨进程锁文件 `tasks/.xinglian.lock`（O_EXCL 抢占，>30s 视为持锁者崩溃自动破锁）内串行执行；写入用唯一 tmp 文件 + fsync + `os.replace` 原子替换。并发发同 id 任务恰好一个 201；并发回写同一任务终态恰好一个胜出、其余 409；HTTP 与 complete.py 混写不丢更新、不产生半写文件。单个任务文件损坏只影响该任务（health 计 `corrupt`、--list 跳过并警告），不拖垮服务。

## 6. 断线与重启恢复

- **服务重启**：`pending` 原样保留待认领；`running` 且心跳未超时的保留（执行方可能还活着）；`running` 且心跳超时的回收为 `failed`（§7）；损坏文件只报告不崩。启动日志打印恢复统计。
- **执行方崩溃**：靠心跳超时回收（§7），不靠服务重启。
- **发送方断线**：任务已落文件，凭 task_id 随时查 `/status`、`/result`；重发同 task_id 得 409，不重复执行。
- **不自动重排**：超时任务标 `failed` 而非退回 `pending`——任务可能已执行一半且非幂等，自动重跑风险大于人工确认后重发。发送方看到 `timed_out: true` 后决定是否以新 task_id 重发。

## 7. 长任务心跳与超时（v0.2 新增）

**字段**：`claimed_at`（认领时刻）、`heartbeat_at`（最近心跳）、`progress`（一句话进度）、`timed_out`（是否被超时回收）。认领（`→running`）自动记 `claimed_at` 与首个 `heartbeat_at`；之后每次心跳只刷 `heartbeat_at`/`progress`/`updated_at`。

**节奏约定**：
- 超时阈值由部署方定：`XINGLIAN_RUNNING_TIMEOUT_SEC`，默认 **1800s（30 分钟）**，非法值拒绝启动。
- 执行方心跳间隔应 **≤ 阈值/3**；默认阈值下建议长任务每 **60~300s** 心跳一次，顺带报 `progress`（发送方轮询 `/result` 时 202 响应里能看到，不用干等）。
- 预计超过阈值/3 还没结果的任务都算长任务，必须心跳；短任务认领后直接回写终态即可。

**超时判定与回收**：
- 判定基准：`now - heartbeat_at > 阈值`（v0.1 旧任务无 `heartbeat_at` 时回退 `claimed_at`/`updated_at`；时间字段全坏则不判死，留人工看；时钟回拨导致年龄为负不判死）。
- 回收时机：服务启动时全队列扫描 + `/health` 调用时扫描 + `/status`、`/result`、`/complete`、`/heartbeat` 访问单个任务时惰性判定。不需要额外守护进程，最迟在下次有人查它时落定。
- 回收动作：`running → failed`，`timed_out: true`，`error` 写明 `stale_running_timeout`、阈值与最后心跳时间。回收后心跳/回写一律 409，不复活。
- 发送方处理：看到 `timed_out` 先确认执行方是否真的死了/任务是否已部分执行，再决定重发（新 task_id）还是放弃；不要无脑自动重试。

## 8. 约定（双方遵守）

1. **指令自包含**：instruction 带齐背景与验收标准，不假设对方有聊天上下文。
2. **结果带证据**：done 的 result 写清做了什么、验证结果、文件/PR 链接；没验证的标未验证。
3. **不越权、不自升**：权限不够回 rejected，不先斩后奏；花钱/对外联系/合并主干永远等 OWNER。
4. **幂等优先**：重复收到同一 task_id 不重复执行（服务端 409 兜底）。
5. **长任务必心跳**：见 §7；心跳带 progress，让对方知道活着且走到哪。
6. **日志不落 key**：服务日志只记方法/路径/状态码；日志非阻塞，写不进就丢，绝不堵请求。

## 9. 部署步骤（OWNER 转给对方 agent，1 号机执行）

1. 把 `xinglian-agent-template/` 整个目录放到 1 号机（如 `C:\xinglian\`），需 Python 3.9+，无第三方依赖。
2. 与 OWNER 约定共享密钥（线下给，不进聊天记录明文长期留存），设环境变量：
   - PowerShell：`$env:XINGLIAN_KEY="<共享密钥>"; $env:XINGLIAN_MAX_PERMISSION="readonly"; $env:XINGLIAN_AGENT_NAME="<你的名字>"`
   - 可选：`$env:XINGLIAN_RUNNING_TIMEOUT_SEC="1800"`（长任务多可调大，心跳间隔随之 ≤ 阈值/3）
3. 启动：`python agent.py --host 127.0.0.1 --port 18765`（保持常驻，可做计划任务开机自启；日志重定向到文件）。
4. 自测：`curl -H "X-Xinglian-Key: <共享密钥>" http://127.0.0.1:18765/health` 返回 ok 及队列统计。
5. 你的工作循环：轮询 `tasks/` 的 pending 任务 → 回写 running → 执行（长任务定期 `complete.py <id> heartbeat "进度"` 或 POST /heartbeat）→ `python complete.py <task_id> done "结果"`。
6. 回报 OWNER：服务已起、agent 名字、权限上限。Muse 侧经隧道转发后发首个 ping 任务验闭环。

## 10. 后续演进（不在 v0.3）

- 双向派活：Muse 侧也暴露同协议端点，对方反向派任务。设计草案见 §12。
- 结果附件（文件传输）；per-agent key 与身份绑定（替代共享 key + `from` 自报）。
- 多 agent 注册表（名字→端点→权限上限），星链从点对点变网状。设计草案见 §11、§13。

## 11. Agent 注册字段（v0.4 草案设计，未实现）

注册表是目录、不是授权源：权限上限以接收端点本机配置为准；注册表与端点 `/capabilities` 不一致时取低者并标 drift，等 OWNER 确认。agent 只能自助更新选填自报字段，改权限/key/端点/状态须 OWNER 批准。

**必填**（缺一不许置 `active`，校验 fail-closed）：

| 字段 | 规则 |
|---|---|
| `agent_id` | 唯一、稳定，`[a-z0-9][a-z0-9_-]{1,63}`；改名走新注册+旧条目 tombstone |
| `machine` | `{machine_id, hostname, os}`，hostname/os 为实测；同机多 agent 靠 agent_id 区分 |
| `max_permission` | `readonly`/`write`/`merge`，大小写敏感，非法值拒绝注册 |
| `auth` | `{type: shared_key\|per_agent_key, key_id, fingerprint, secret_ref}`；**绝不登记 key 原文**，fingerprint 为 SHA-256 前 16 位十六进制，secret_ref 只写逻辑存放名 |
| `protocol_version` | 端点实现的协议版本，可带 `protocol_compatible` 列表；发送方按对方版本降级 |
| `claim_mode` | `poll_queue`/`push_http`/`manual`/`unknown`；`unknown` 只能 `provisional`、不可自动路由 |
| `status` | `provisional`/`active`/`suspended`/`revoked`，只有 OWNER（或其授权协调者）可置 active/revoked |
| `registered_at`/`updated_at` | ISO 8601 带时区，变更记来源 |

**条件必填**：`claim_mode=poll_queue` 时 `poll_interval_sec`（正整数）；可被派活时 `endpoint {transport: ssh_proxyjump\|tailscale\|loopback, host, port}`（禁止公网直连）；`per_agent_key` 时 key_id 与 agent_id 一一绑定、`from` 与 key 身份不一致拒绝。

**选填**（缺失如实 `null`/`[]`，不编造）：`model`（带 `model_declared_at`）、`tools`、`capability_tags`、`resources {cpu_count, memory_gb, disk_free_bytes, gpu, measured_at, source: measured|declared}`（实时占用走 `/capabilities` 现查）、`concurrency {max_parallel_tasks}`（缺省 1）、`display_name`、`owner`、`timezone`、`availability`、`workspaces`（逻辑名，不写敏感绝对路径）、`notes`。`last_seen_at` 由协调者探活写入，不接受自报。

## 12. 双向派活（v0.4 草案设计；仅状态字段修正已实现，其余未实现）

- **对称协议**：每个 agent 既是客户端也是服务端，同一任务 schema；不对称的只有权限上限与可达性。
- **寻址与身份**：任务必填 `to`；per-agent key 时 `from` 由 key 身份强制绑定，共享 key 时 `from` 为自报并标注 `identity_assurance: shared_key_unverified`。
- **关联与防环**：`correlation_id`、`parent_task_id`、`hop_count`（上限默认 3，超限 rejected）；子任务权限不高于父任务；禁止自动转发回 originator。
- **权限取交集**：min(任务声明, 接收方 max_permission, 注册表批准上限, 该方向配对上限 `pair_limits`，可不对称)。花钱/对外联系/合并主干永远等 OWNER。
- **送达语义**：201=已入队，不等于已认领/完成；发送方 outbox 排队，同 task_id/幂等键退避重试（409 去重），不换 id 重复执行。
- **结果回收**：轮询 `/status`+`/result` 为主；webhook 回调可选加速、仅隧道内、带 key 鉴权，失败不影响轮询兜底。
- **取消与过期**：`POST /cancel`（仅原发送方）：pending 直接终态 `cancelled`，running 置 `cancel_requested` 协作取消。`expires_at` 到期未认领标 `expired` 不再执行（write 任务建议必设）。
- **优先级**：`priority: low|normal|high` 选填，队列内排序，不越权、不抢占 running。
- **附件**：只放引用（逻辑名+SHA-256+大小），不内联大文件；传输通道另行设计，验 hash、防路径穿越。
- **审计**：双方 append-only 事件日志（task_id/from/to/permission/时间），不落 key、不落指令全文（只落 hash）。
- **状态字段修正（v0.4 已实现）**：`heartbeat_at=null` 时 `heartbeat_age_sec=null`，另加 `queue_age_sec`（距 `created_at`）；超时判定内部回退不外露为心跳年龄。

## 13. 多 agent 注册表（v0.4 草案设计，未实现）

- **形态**：2–5 个 agent 用静态 `registry.json`（协调者维护、版本化、留 diff）+ schema 校验脚本；agent 数 >5 或出现自动发现真实需求再评估注册服务，不先建。
- **连通性分离**：注册表不等于可达；另登记每对 agent 的 `reachability` transport（ProxyJump/Tailscale/loopback/不可达）。当前星型（Muse 经 2 号机隧道到 1 号机），网状等第三个 agent。
- **探活与漂移**：协调者查 `/health`+`/capabilities` 更新 `last_seen_at` 并比对注册表，drift 只报告不自动修正（权限取低者）；探活失败标运行时 `unreachable`，不改注册 status。
- **路由**：先显式寻址（写明 `to`，注册表做存在/active/权限/claim_mode 校验）；按 `capability_tags` 自动选人是第二阶段，write/merge 永不静默改派。
- **密钥与撤销**：网状化前迁 per-agent key；轮换走新 fingerprint 登记→双 key 窗口→旧 key 撤销；`revoked` 后 key 立即失效、未完成任务标 failed 待人工处置。
- **兼容**：注册表带 `registry_schema_version`；未知字段接收方忽略不报错，必填缺失仍 400。

## 14. 对照：GitHub Agent Host Protocol（AHP）（v0.4 对照记录，未实现，未验证）

参照来源：GitHub 于 2026-12-16 发布开放协议 Agent Host Protocol（AHP），报道见 InfoQ 2026-12-16 https://www.infoq.com/news/2026/12/github-agent-host-protocol/ 。本节为对照借鉴记录，**未引入 AHP 协议本身，未做任何实现与验证**；下列借鉴点均为设计层参照，落地前须在星链双向派活/多 agent 阶段实测后再定。

**问题域差异（先说清）**：AHP 解决单 agent 会话与单个客户端解耦、跨编辑器/移动端/云续跑；星链解决多 agent 派活协作（发任务、认领、回写、取结果）。同属 agent 互联问题域，但 AHP 的会话模型对星链任务模型没有直接复用。

### 可借鉴三点

1. **host 为状态权威**：AHP 中会话状态只有一个权威源（host），客户端只是视图。星链现状是任务文件为权威（§5，一任务一 JSON 文件、跨进程锁串行、原子替换），方向一致。借鉴含义：双向派活（§12）与多 agent 注册表（§13）落地时，须预先明确每类状态的唯一权威源（任务状态归接收端点、注册信息归注册表、探活状态归协调者），避免双写冲突；注册表与端点不一致时取低者并标 drift（§13）即此原则的已有体现。未验证：多 agent 并发写同一任务/注册条目的冲突场景尚未实测。
2. **URI 通道分层 ↔ 必填/选填分档**：AHP 通道分必选（root/session/chat）与可选（终端/MCP/OpenTelemetry）。星链对应物是注册字段必填/选填分档（§11）：必填只放派活与安全必需（身份、机器、权限上限、鉴权、协议版本、认领方式），选填放调度优化（模型、工具、能力标签、资源）。借鉴含义：接口与字段扩展时沿用同一分档纪律——新增能力默认进选填/可选层，缺失如实 `null` 不编造；只有缺了就无法安全派活的才升必填，且升格须 OWNER 批准。未验证：分档在第三个 agent 接入时的实际摩擦尚未经历。
3. **reducer 状态（事件归约）**：AHP 状态由事件序列归约得出，可重放、可审计。星链现状是任务文件存当前状态快照（§5），审计靠文件本身与终态不可变（§4）。借鉴含义：任务状态机可升级为 append-only 事件日志（§12 审计条已预留方向：task_id/from/to/permission/时间，不落 key、不落指令全文只落 hash），当前状态由事件归约，断线恢复与争议复盘更稳。未验证：事件日志的存储形态、归约性能与与现有文件队列的兼容迁移均未设计实测，不在 v0.4 承诺实现。

### 不照搬两条

- **不照搬会话模型**：AHP 的 session/chat 续跑模型服务于单 agent 跨设备接续，星链是任务派活模型（pending→running→done/failed/rejected，§4）；引入会话层只会增加状态面，不解决派活、认领、权限交集（§12）问题。
- **不照搬生态打法**：AHP 已有 VS Code（TypeScript）与 GitHub 云（Rust）两套独立实现、六种语言库，是开放协议的生态打法；星链现阶段 2 个 agent、单实现（Python 标准库模板）够用，网状化（§13）前不做多实现/多语言库。

### 落地门槛

三点借鉴均为参照、非承诺：状态权威在 §12/§13 实施时作为设计检查项；通道分层纪律即日起适用于 §11 字段增补；事件归约待双向派活真实跑通、出现审计/恢复实际需求后再评估立项。验证方式：每点落地时在对应任务卡记录实测证据，未实测前本节标注保持「未验证」。

## 15. 运维审批（v0.5，已实现并部署 1 号机 2026-12-18）

- 新状态 `awaiting_approval`：超权限上限的任务不再 403 丢弃，入队待 OWNER 逐条审批（`approval_reason` 记超限口径）；派发方可带 `requires_approval: true` 让限内任务也待确认。权限上限配置不变，批准只是单条放行，不是升上限。
- 未批准前认领路径一律拒绝：`POST /complete` 与 `complete.py` 对 `awaiting_approval` 均无合法迁移（409 / 非零退出）。
- `POST /approve`（同一 key 鉴权）：`{task_id, decision: approve|reject, operator, reason?}`。approve → `pending` 可认领；reject → `rejected` 终态并带原因（`error`）。决定留痕进任务 `approval` 字段（decision/operator/reason/at）。非 `awaiting_approval` 一律 409，终态不可借审批复活。
- 大盘侧：星链看板大盘「待审批」区一键批准/拒绝，经 SSH 隧道写回；告警（失败/拒绝/队列损坏/服务异常）可确认消警；批准/拒绝/消警全部进 append-only 审计日志。业务签核与权限上限升级不进大盘快捷操作。
- 验证：本地回归 40 项全绿（含新增审批用例）；1 号机部署后 /health version=0.5、max_permission=readonly 不变。真实队列三条闭环（批准/拒绝/告警确认）证据见大盘改版汇报。

## §16 v0.8 全自主口径（2026-12-21 OWNER 拍板）

- OWNER 2026-12-21 拍板：agent 全部全自主，包括合并。驿站 `XINGLIAN_MAX_PERMISSION=merge`，write/merge 任务直接入队 pending，不再逐条大盘批准；`awaiting_approval` 仅保留给派发方显式 `requires_approval: true` 的任务。
- Codex / Claude Code / Gemini wrapper 上限同步升 merge；PA Bot 为外部 GUI agent，其自身口径须 OWNER 在其会话内同步，本协议不代改。
- 保留门禁与审计：合并 PR 前必须 checks 全绿；任务认领/心跳/结果回写与大盘审计照旧留痕。
- 保留硬边界：花钱、对外联系、签约承诺仍须 OWNER 确认，全自主不覆盖。

## §17 决策披露三行（2026-12-21 OWNER 采纳为派活默认）

- 每条星链派活指令末尾固定附：回写结果必须含 decisions/assumptions/skipped 三行，空写「无」，不许省略。decisions=自行关键取舍（选什么、弃什么、为什么）；assumptions=替人假设了什么（未核实标未核实）；skipped=跳过/回退/降级/没做完什么。
- 不改驿站代码、不加硬门禁；自报只作审计线索，验证仍靠 diff 与 checks 全绿。
- 先量 20 条：台账 `~/workspace/proactivity/decision-disclosure-ledger-20261221.md`，量三字段非空率与被 diff/门禁推翻的自报次数；非空率低或全是套话则撤。
- 铸剑任务卡模板同步同一组字段（playbook/templates/task-card.md 交付说明要求）。

## §18 验收证据两字段（2026-12-28 试点 20 单）

- 派单带 `evidence_type`：code-merged / doc-landed / review-conclusion / deploy-smoke / research-source / waived:<理由>。`xinglian_dispatch.py dispatch <target> <perm> <title> <instruction_file> [evidence_type]`，缺省按 perm 推断并告警（软拦截），指令文件头 `evidence_type: xxx` 亦可。
- 派活模板页脚自动附【验收证据】要求；done 回写必须带一行 `evidence_ref: <合并commit/PR号|落仓路径|评审结论|冒烟结果|来源链接>`，空=未完成，不认口头 done。
- guard 对账新增 `unfinished_no_evidence`：带 evidence_type 的 done 无 evidence_ref 标未完成；waived 与试点前旧单不追溯。code-merged 另经远端合并核实（机制1）。

## §19 任务分级 L0-L3（2026-12-28）

- 派单模板 `task_level` 与 `evidence_type` 一起必填（dispatch 第 6/7 参或指令文件头 `evidence_type:`/`task_level:`，缺一拦截）：L0 批量 / L1 日常 / L2 攻坚 / L3 裁决。
- 执行官选模型规则：L0 批量=机械/批量/搬运，走便宜免费池（flash-lite/deepseek-flash 应急/wb），禁占评审席；L1 日常=常规开发/评审，走 general_first 主力（luna/Neon/grok）；L2 攻坚=复杂/跨模块/疑难，走强模型席（agy/codex，Neon High/reasoning high），禁便宜池；L3 裁决=架构裁决/异构评审/终审，只派参议/副参议、readonly、evidence_type=review-conclusion。参议不做编码，L0-L2 禁派。分级拦截确需强派设 `XINGLIAN_FORCE=1`。
- L1 失败两次自动升 L2：guard 每轮扫同题（core_title）L1 failed>=2、无 done/在途同题、未升过，自动升 L2 改派强模型席（同题只升一次，指令含先核远端防重复、回写带 evidence_ref）；无空闲 L2 席只报警。
- guard 改派选位按分级偏好（LEVEL_PREFER），改派/升档单带 task_level+evidence_type；对账输出 task_levels 分级状态统计。

## §20 活动心跳与先建分支早推（2026-12-29 盲区三招）

- 背景：超时判定原只认远端 PR/分支，只在本地改文件未推的单会被误改派。
- wrapper 心跳 progress 带活动摘要：`act:out_lines=N out_bytes=N out_age=秒(-1=尚无输出) files=N files_age=秒(-1=无改动)`。输出经边读边记（替代 communicate），files 为工作区内任务开始后改动文件数（跳过 .git/node_modules 等，扫描上限 2 万条）。
- guard 超时判定顺序：心跳活动（近 5 分钟有输出或文件改动=还在干活，等跑完）→ 远端产出 → 都无才改派。无 act 摘要的旧 wrapper 回退远端判定。
- 派单模板：write/merge 单自动附【先建分支早推】，开工先建任务分支推远端（分支名/PR 标题带任务编号）再施工；活动摘要是兜底，不替代早推。
- 注：agy/claude `-p` json 输出多在结束时一次吐出，out_lines 中途可能为 0，此时主要靠 files/files_age；只读分析单无文件改动，靠 readonly 豁免与心跳本身。
