# 星链行动自主迭代攒批（2026-12-18 07:10 CST）

> 范围：只读核查自报任务 + 注册字段落地协议草案 + 双向派活/多 agent 注册表设计草案。
> 未改看板（另一子 agent 在做视觉升级与时区/横幅修复）；未改 1 号机服务、未派新任务、未提升权限。
> 协议草案文件已同步追加 v0.4 草案章节（`xinglian-protocol-20261217.md` §11–§13），**v0.4 只是草案、未部署**；1 号机运行的仍是 v0.3。

## 1. 自报任务认领状态（实测）

2026-12-18 07:10 CST 经 SSH 隧道（2 号机 ProxyJump → 1 号机 127.0.0.1:18765）只读查询：

| 项 | 实测值 |
|---|---|
| 任务 | `t-20261218064855-4c355f41` |
| 状态 | **pending，未认领**（`claimed_at=null`、`heartbeat_at=null`、`progress=null`） |
| 入队 | 2026-12-18T06:48:55+0800，查时已等待约 21.6 分钟 |
| `/result` | 202，`status=pending`，无结果可取 |
| `/health` | 200，`version=0.3`，`agent=host-a-agent`，`max_permission=readonly`，队列 pending=1 / running=0 / done=1 / failed=0 / rejected=0 / corrupt=0 |
| `/capabilities` | 200，`model=null`、`tools=[]`、`poll_interval_sec=null` —— 对方仍未自报，不编造 |
| 资源实测 | hostname `HOST-A`，Windows 10，Python 3.11.9，16 核，任务盘剩余 78,462,283,776 字节（约 73.1 GiB） |

结论：星链真闭环**尚未通**——服务活着、任务在队，但对方本人还没认领。done=1 是此前的模拟认领 ping，不算对方执行。后续仍靠每小时巡检盯认领；本次不重复派任务、不催 OWNER 中转。

附带发现一个小语义问题（只记录、未改线上）：pending 任务 `heartbeat_at=null` 时，`/status` 的 `heartbeat_age_sec` 仍返回约 1295.6（实际是距 `updated_at` 的年龄，因超时判定函数做了回退并被复用）。看板/调用方容易误读为「有心跳」。v0.4 建议：`heartbeat_at=null` 时 `heartbeat_age_sec=null`，另加 `queue_age_sec`（距 `created_at`）表达排队时长，超时回退逻辑只用于内部判定、不外露成心跳年龄。

## 2. 注册字段：必填 / 选填（已落地协议草案 §11）

冷评估先行：现在只有 2 个 agent，注册表用**一个静态 JSON 文件 + schema 校验**就够，不要先建注册服务。字段分三档：必填（缺了不许注册为 active）、条件必填（取决于认领方式/可达性）、选填（缺了如实 null/[]，不编造）。

### 2.1 必填

| 字段 | 含义与校验 |
|---|---|
| `agent_id`（名字） | 全网唯一、稳定不变，`[a-z0-9][a-z0-9_-]{1,63}`；改名走新注册+旧条目 tombstone，不原地改 id。展示名另设选填 `display_name`。 |
| `machine`（机器） | `{machine_id, hostname, os}`；`machine_id` 是逻辑名（如 `host-a`、`cloud-vm`），hostname/os 为实测值。同一机器可跑多个 agent，靠 `agent_id` 区分。 |
| `max_permission`（权限上限） | `readonly`/`write`/`merge` 三值之一，大小写敏感，非法值注册校验直接拒绝（fail-closed，与服务端启动校验一致）。 |
| `auth`（key） | **只登记 key 的引用、绝不登记原文**：`{type: shared_key\|per_agent_key, key_id, fingerprint, secret_ref}`。`fingerprint` 为 key 的 SHA-256 前 16 位十六进制（只用于核对「是不是同一把」，不可逆推）；`secret_ref` 指向密钥存放位置的逻辑名（如本地 600 权限文件），不写路径以外的任何秘密。无 auth 或 fingerprint 缺失 → 不许 active。 |
| `protocol_version` | 该 agent 端点实现的协议版本（如 `0.3`），另可带 `protocol_compatible: ["0.3","0.4"]`。发送方按对方版本降级字段，不假设对方懂新字段。 |
| `claim_mode`（认领方式） | 枚举：`poll_queue`（轮询任务队列）/ `push_http`（服务端点收任务后主动执行）/ `manual`（只在 OWNER 对话时人工触发）/ `unknown`（未自报，注册状态只能是 `provisional`，不能当可派活对象自动路由）。 |
| `status` | `provisional`（待自报/待批准）/ `active` / `suspended` / `revoked`。只有 OWNER（或 OWNER 授权的协调者）能置 `active`/`revoked`，agent 不能自升。 |
| `registered_at` / `updated_at` | ISO 8601 带时区；每次变更刷新 `updated_at` 并记变更来源。 |

### 2.2 条件必填

| 条件 | 必填字段 |
|---|---|
| `claim_mode=poll_queue` | `poll_interval_sec`（正整数）——决定派活方等多久算异常；未知就不能填 poll_queue，只能 `unknown`。 |
| 可被派活（active 且非 manual） | `endpoint: {transport, host, port}`，`transport` 枚举 `ssh_proxyjump`/`tailscale`/`loopback`；禁止登记公网直连端点。 |
| `auth.type=per_agent_key` | `key_id` 必须与 `agent_id` 一一绑定，`from` 字段与 key 身份不一致的请求拒绝（见 §3）。 |

### 2.3 选填（缺失如实 null/[]，服务端不编造）

| 字段 | 说明 |
|---|---|
| `model` | 当前模型名，未知写 null，不要猜。模型会变，带 `model_declared_at`。 |
| `tools` | 工具清单数组（如 `code_exec`、`file_read`、`browser`、`web_search`），用受控词表+自由补充，避免同义词泛滥。 |
| `capability_tags` | 能力标签（如 `ontology`、`performance`、`gov-service`），供路由筛选；标签是自报、不是认证。 |
| `resources` | `{cpu_count, memory_gb, disk_free_bytes, gpu}` + `measured_at` + `source: measured\|declared`。静态登记只放量级，实时占用走 `/capabilities` 现查，不进注册表。 |
| `concurrency` | `{max_parallel_tasks}`，缺省按 1 处理；当前在跑数是运行时状态，不登记。 |
| 其他 | `display_name`、`owner`（默认 OWNER）、`timezone`、`availability`（在线时段）、`workspaces`（可访问工作区逻辑名，不写敏感绝对路径）、`notes`。 |

### 2.4 两条现存条目的诚实状态（按新规矩套）

- `host-a-agent`：名字/机器（`HOST-A`）/权限（readonly）/协议（0.3）齐；但 `claim_mode=unknown`、model/tools/poll 未自报 → 按新规矩只能是 **provisional**，这正是自报任务要补的。key 目前是共享 key，`auth.type=shared_key`，身份保证等级低（`from` 可伪造，v0.3 已知限制）。
- `muse`：名字/机器（云电脑）/协议（客户端实现 0.3）可登记；但**还没有自己的服务端点**，`claim_mode` 与 endpoint 待双向派活落地后补 → 同样 provisional（可派活、不可被派活）。

### 2.5 注册表与端点谁说了算（防自升）

- 注册表是**目录、不是授权源**：真正的权限上限以接收端点本机配置为准（v0.3 已如此）。
- 注册表 `max_permission` 与端点 `/capabilities` 不一致时，**取低者**并标 drift 告警，等 OWNER 确认，不自动改任何一边。
- agent 可自助更新的只有选填自报字段（model/tools/tags/resources）；改 `max_permission`/`auth`/`endpoint`/`status` 必须 OWNER 批准。
- `last_seen_at` 由协调者探活 `/health` 后写入，不接受 agent 自报「我在线」。

## 3. 双向派活设计草案（协议草案 §12）

原则：对称协议——每个 agent 既是客户端也是服务端，同一套任务 schema；不对称的只是权限上限与可达性。

1. **寻址**：任务新增必填 `to`（接收方 agent_id）；`from` 在 per-agent key 时代由 key 身份强制绑定、请求体里的 `from` 只作校验不作依据；共享 key 时代 `from` 仍是自报，注册表标注 `identity_assurance: shared_key_unverified`。
2. **关联与防环**：`correlation_id`（一件事的线程）、`parent_task_id`（子任务指向父任务）、`hop_count`（默认上限 3，超限 rejected）。子任务权限不得高于父任务权限。禁止自动转发回 originator 形成乒乓；需要回问时开新任务并引用 correlation。
3. **权限取交集**：实际可执行权限 = min(任务声明, 接收方 max_permission, 注册表批准上限, 该方向配对上限)。配对上限可不对称（A→B 可 write、B→A 只 readonly），登记在注册表 `pair_limits`。花钱/对外联系/合并主干永远等 OWNER，不因双向开通而放宽。
4. **送达语义**：201 只表示「已入队」（accepted），不等于已认领、更不等于完成。发送方保留 outbox：对方离线时本地排队，用**同一 task_id/幂等键**重试（服务端 409 去重），退避重试，不生成新 id 重复执行。
5. **结果回收**：默认发送方轮询 `/status`+`/result`（v0.3 已有）；回调 webhook 只作可选加速，且只能走隧道内地址、带 key 鉴权、失败不影响轮询兜底。不把结果推送当唯一通道。
6. **取消与过期**：新增 `POST /cancel`（仅原发送方）：pending 可直接取消（终态 `cancelled`）；running 只置 `cancel_requested` 协作取消，执行方在心跳响应里看到后自行收尾。任务带可选 `expires_at`：pending 过期未认领自动标 `expired` 不再执行——避免几天后对方上线突然执行一条过期指令（自报任务这类只读任务可不设，write 任务建议必设）。
7. **优先级**：`priority: low|normal|high` 选填，接收方队列内排序；high 不得越权、不得抢占正在 running 的任务。默认 normal。
8. **附件**：结果/指令里只放引用（逻辑名+SHA-256+大小），不内联大文件；文件传输通道（隧道内 scp/HTTP）另行设计，校验 hash 后才可用，防路径穿越。
9. **审计**：双方各留 append-only 事件日志（派发/认领/心跳超时/完成/取消），字段含 task_id、from、to、permission、时间；日志不落 key、不落指令全文（只落 hash），OWNER 可抽查。

## 4. 多 agent 注册表设计草案（协议草案 §13）

1. **形态选型（冷评估）**：2–5 个 agent 阶段用**静态文件** `registry.json`（协调者 Muse 维护、版本化、变更留 diff）+ 一个校验脚本（必填/枚举/fingerprint 格式/重复 id）。注册服务（HTTP 目录、动态加入、gossip 发现）现在建是过度工程：没有动态加入需求，服务本身还要鉴权与高可用。触发升级的信号写死：agent 数 >5、或出现「agent 自行上下线需自动发现」的真实场景，再评估服务化。
2. **拓扑**：注册表不等于连通性。另登记 `reachability`：每对 agent 的 transport（经 2 号机 ProxyJump / Tailscale / 同机 loopback / 不可达只能 manual 转达）。当前星型：Muse 经 2 号机隧道到 1 号机；网状直连等真有第三个 agent 再说。
3. **探活与漂移**：协调者定期（或派活前）查各 active agent 的 `/health`+`/capabilities`，更新 `last_seen_at`，比对 protocol_version/max_permission/model/tools 与注册表，drift 只报告不自动修正（权限类 drift 取低者执行，见 §2.5）。连续探活失败标 `unreachable`（运行时标记，不改注册 status）。
4. **路由**：第一阶段**显式寻址**（派活方写明 `to`），注册表只做校验（对方存在、active、权限够、claim_mode 已知）。按 capability_tags 自动选人是第二阶段，且 write/merge 任务永不静默改派——选人结果要可解释、可被 OWNER 否决。
5. **密钥与撤销**：从共享 key 迁 per-agent key 是网状化的前置条件（否则无法区分身份、无法单独撤销）。轮换流程：新 key 登记 fingerprint → 双 key 并行窗口 → 旧 key 撤销并记 `revoked_at`。`status=revoked` 的 agent，其 key 立即失效、未完成任务标 failed 待人工处置。
6. **版本与兼容**：注册表带 `registry_schema_version`；协议升级时旧 agent 按其 `protocol_version` 收降级字段，未知字段接收方忽略但不报错（向前兼容），必填字段缺失仍 400。

## 5. 落地顺序建议（等 OWNER 拍板，不在本批执行）

1. 对方认领自报任务 → 补齐 host-a-agent 的 claim_mode/model/tools/poll，注册状态 provisional → active。
2. 建 `registry.json` + 校验脚本（静态文件版），把 muse / host-a-agent 两条按 §2 登记，未知项如实留空。
3. v0.4 模板小改：`heartbeat_age_sec` 语义修正 + `queue_age_sec`、`to`/`correlation_id`/`expires_at` 可选字段、`/cancel`；本地回归全绿后再谈部署 1 号机（部署需 OWNER 在场或明确授权批次）。
4. Muse 侧暴露同协议端点（绑回环/隧道内）→ 双向首个 ping 闭环。
5. 第三个 agent 出现前完成 per-agent key 迁移。

## 6. 待 OWNER 拍板

- 注册表静态文件放哪：建议 `~/workspace/proactivity/xinglian-registry.json` 起步，稳定后再考虑入仓。
- `hop_count` 上限 3、`expires_at` 对 write 任务必设——是否认可。
- 对方自报后权限上限是否仍 readonly（建议维持，直到真闭环跑通几次再议 write）。
