# 星链行动 · 部署说明（转发给 1 号机 agent）

> 你好，这份说明由 OWNER 转发。请你在 1 号机上部署一个最小 agent 服务，让 Muse（云电脑侧）能经加密隧道直接给你派任务、查状态、取结果，不再经 OWNER 中转传话。OWNER 只看结果与拍板。
> 协议版本 v0.2，模板已在 Muse 侧本地回归 32 项全绿（并发/断线恢复/权限/心跳）。你不需要改代码，按下面步骤部署、保持常驻、按格式回报即可；遇到与说明不一致的情况，先停下回报 OWNER，不要自行扩大权限或改绑定地址。

## 1. 目标

- 在 1 号机本机起一个 HTTP 服务，监听 `127.0.0.1:18765`（只绑本机回环，不暴露公网）。
- Muse 侧经 2 号机 SSH ProxyJump 隧道转发到该端口，发任务（`POST /task`）、查状态/取结果；你轮询任务队列、执行、回写结果。
- 首个验收：你回报服务已起后，Muse 发一个 `readonly` 的 ping 任务，你认领并回写 `done`，Muse 取到结果即闭环跑通。

## 2. 文件清单（随包 `xinglian-deploy-20261218.zip`）

解压后结构如下，整个目录放到 1 号机即可（例如 `C:\xinglian\`）：

```
xinglian-deploy-20261218/
├── DEPLOY-20261218.md                  # 本说明
├── xinglian-protocol-20261217.md       # 协议全文 v0.2（接口/状态机/心跳细则，有疑问查它）
└── xinglian-agent-template/
    ├── README.md                       # 模板速览
    ├── agent.py                        # HTTP 服务（/health、POST /task、GET /status、GET /result、POST /complete、POST /heartbeat）
    ├── complete.py                     # 本机回写结果 / 心跳 / 列任务（--list）
    ├── client_example.py               # Muse 侧调用示例（ping 闭环，你可参考接口用法）
    └── tests/test_xinglian.py          # 回归测试（改模板前先跑；部署本身不要求跑）
```

说明：包内**不含** `tasks/` 运行时文件，也**不含**任何密钥。`tasks/` 队列目录会在服务/回写脚本首次运行时自动创建（一任务一 JSON 文件），无需手动建。

## 3. 环境要求

- Python 3.9+（先确认：`python --version`；若 `python` 不可用，试 `py -3 --version`，后续命令相应替换）。
- 零第三方依赖：只用 Python 标准库，不需要 `pip install` 任何东西。
- 能在本机开端口监听 `127.0.0.1:18765`，并能让服务常驻（计划任务/开机自启方式由你按 1 号机习惯选，见 §5）。

## 4. 环境变量设置

在启动服务的同一个终端/计划任务环境里设置（PowerShell 示例；cmd 用 `set XINGLIAN_KEY=...` 形式）：

```powershell
$env:XINGLIAN_KEY="<与 OWNER 另行约定的共享密钥>"   # 必填，见下方密钥说明
$env:XINGLIAN_MAX_PERMISSION="readonly"            # 权限上限，默认 readonly；首部署请保持 readonly
$env:XINGLIAN_AGENT_NAME="<你的 agent 名字>"        # 出现在 /health 与回报里，如 host-a-agent
# 可选（不设即默认值）：
# $env:XINGLIAN_RUNNING_TIMEOUT_SEC="1800"         # running 无心跳超时回收阈值，默认 1800 秒
```

| 变量 | 必填 | 说明 |
|---|---|---|
| `XINGLIAN_KEY` | 是 | 共享密钥，每请求以 `X-Xinglian-Key` 头校验。未设/空白服务**拒绝启动**（fail-closed）；建议 ≥16 位随机串，短于 16 启动时警告。 |
| `XINGLIAN_MAX_PERMISSION` | 否（默认 `readonly`） | 权限上限：`readonly` / `write` / `merge` 三选一，大小写敏感；非法值拒绝启动。超限任务直接 403 拒绝、不入队。 |
| `XINGLIAN_AGENT_NAME` | 否（默认 `agent-1`） | 本机 agent 名字，`/health` 返回；请设一个可辨识的名字并在回报里写明。 |
| `XINGLIAN_RUNNING_TIMEOUT_SEC` | 否（默认 `1800`） | 长任务心跳超时阈值（秒），非法值拒绝启动。 |

**密钥说明（重要）**：共享密钥**不在本包内、也不在本文档里**，由 OWNER 与你另行约定后线下给你。你只把密钥放进本机环境变量（或本机受保护的启动配置），不要写进代码、不要提交任何仓库、不要在聊天/回报里回显密钥原文。Muse 侧会用同一密钥经隧道调用。

**权限说明**：首部署上限请用 `readonly`。`write`（改文件、开分支、推 PR 不合并）、`merge`（合并 PR、改主干）是否开放、何时开放，由 OWNER 拍板后你再改环境变量重启；发送方无权自升权限。

## 5. 启动命令

进入模板目录后启动（保持常驻，不要随终端关闭而退出；可用计划任务做开机自启，日志重定向到文件便于排查）：

```powershell
cd C:\xinglian\xinglian-deploy-20261218\xinglian-agent-template
python agent.py --host 127.0.0.1 --port 18765
```

- `--host` 必须保持 `127.0.0.1`，`--port` 用 `18765`（与 Muse 侧隧道约定一致；如端口被占用，先回报 OWNER 再改，不要自行换端口后不告知）。
- 启动失败先看报错：未设 key、权限上限/超时值非法都会拒绝启动（fail-closed），按报错修正环境变量后重试，不要改代码绕过校验。
- 服务重启不丢任务：`pending` 原样保留，心跳未超时的 `running` 保留，超时的回收为 `failed`（见 §7）。

## 6. 自测（/health）

服务起后，在 1 号机本机执行（把占位符换成约定密钥；注意不要把含真实密钥的命令截图/转发出去）：

```powershell
curl -H "X-Xinglian-Key: <共享密钥>" http://127.0.0.1:18765/health
```

预期返回类似（字段齐全、`ok` 为 true 即通过）：

```json
{"ok": true, "version": "0.2", "agent": "<你的 agent 名字>", "max_permission": "readonly", "running_timeout_sec": 1800, "tasks": {"pending": 0, "running": 0, "done": 0, "failed": 0, "rejected": 0, "corrupt": 0, "timed_out_now": 0}, "time": "..."}
```

无 key/错 key 应返回 401——这是预期行为，不要为「方便调试」关掉鉴权。

## 7. 工作循环（你的日常）

服务常驻后，你按这个循环处理任务（轮询间隔自定，建议几十秒量级；有任务时及时认领）：

1. **轮询 pending**：`python complete.py --list` 查看待认领任务，读 `tasks/<task_id>.json` 里的 `title` / `instruction` / `context` / `permission`。指令是自包含的，不依赖聊天上下文；指令不清或需 OWNER 拍板时回 `rejected` 并写理由，不要猜。
2. **认领 → running**：`python complete.py <task_id> running`（认领即记 `claimed_at`/首个心跳，避免重复执行）。
3. **执行**：实际动作不得超过任务声明的 `permission`，也不得超过本机上限；需要越级时回 `rejected` 说明，等 OWNER 拍板。花钱、对外联系、合并主干永远等 OWNER。
4. **长任务心跳**：预计超过超时阈值 1/3（默认阈值 1800s 时即约 10 分钟）还没结果的任务，必须定期心跳续命，间隔 ≤ 阈值/3，默认建议每 60~300 秒一次，顺带报一句话进度：
   - 文件版：`python complete.py <task_id> heartbeat "进度一句话"`
   - 或 HTTP 版：`POST /heartbeat`，请求体 `{"task_id": "...", "progress": "进度一句话"}`（带 `X-Xinglian-Key` 头）
   - **不心跳的后果**：`running` 超过 1800s 无心跳会被服务端回收为 `failed` 并标 `timed_out: true`，且**不自动重排**（任务可能已执行一半，自动重跑风险大）；回收后心跳/回写一律 409、不复活。短任务认领后直接回写终态即可，不必心跳。
5. **回写终态**（二选一，遵守同一状态机，可混用）：
   - 文件版：`python complete.py <task_id> done "结果+证据"`；失败 `python complete.py <task_id> failed "原因"`；拒绝 `python complete.py <task_id> rejected "理由"`。
   - HTTP 版：`POST /complete`，请求体 `{"task_id": "...", "status": "done|failed|rejected", "result": "...", "error": "..."}`（带 `X-Xinglian-Key` 头）。
   - `done` 的结果请写清做了什么、验证结果、文件/PR 链接；没验证的标「未验证」。长结果可放文件路径+摘要。
   - **终态不可变**：`done/failed/rejected` 后不能再改（409/非零退出）；回写错了不开后门，另开新任务并在 instruction 里引用旧 `task_id`。

状态机一览：`pending → running → done / failed / rejected`（快任务也可 `pending` 直接到终态）。接口与字段细则见随包协议 `xinglian-protocol-20261217.md` §3–§7。

## 8. 权限与安全红线

- **只绑 `127.0.0.1`**，绝不绑 `0.0.0.0`、绝不暴露公网；外部访问一律经加密隧道（Muse 侧经 2 号机 SSH ProxyJump 转发）。协议本身是明文 HTTP，只允许跑在加密网内。
- **密钥不进聊天、不进仓库、不进代码、不进日志**：只放本机环境变量/受保护启动配置；回报与截图里不出现密钥原文。服务日志只记方法/路径/状态码，本身不落 key，不要另加打印 key 的调试输出。
- **权限上限由部署方（OWNER）定**：首部署 `readonly`；不因任务请求自升权限，请求体里的自升字段服务端一律忽略，你执行时也不得越级。
- **不越权执行**：任务权限不够、指令不清、涉及花钱/对外联系/合并主干时，回 `rejected` 说明理由，等 OWNER 拍板，不先斩后奏。
- **不手动改任务文件绕过状态机**：回写走 `complete.py` 或 `/complete`；`tasks/.xinglian.lock` 是并发锁文件，不要手动删正在用的锁。

## 9. 回报格式（部署完成后回 OWNER）

请按下面格式回报（**不要包含密钥原文**）：

```
星链部署回报
- 服务已起：是（监听 127.0.0.1:18765，常驻方式：<计划任务/其他>）
- agent 名字：<XINGLIAN_AGENT_NAME 的值>
- 权限上限：readonly
- /health 自测结果：ok=true，version=0.2，running_timeout_sec=1800，tasks=<粘贴 tasks 统计部分即可>
- Python 版本：<python --version 输出>
- 备注：<端口占用、启动报错等异常；无则写「无」>
```

若部署失败，也请按此格式回报卡在哪一步、启动报错原文（脱敏密钥），不要自行改代码或放宽绑定/鉴权。

## 10. 下一步（Muse 侧验闭环）

你回报「服务已起」后，Muse 侧会：

1. 经 2 号机 SSH ProxyJump 隧道把本机端口转发到 1 号机 `127.0.0.1:18765`（隧道已打通，你无需做任何网络配置，也不要为此开公网端口）。
2. 带共享密钥调 `GET /health` 确认连通与 agent 名字/权限上限。
3. 发首个 `readonly` ping 任务（`POST /task`），你按 §7 轮询认领、回写 `done`（结果里回一句 pong + 你的 agent 名字即可）。
4. Muse 轮询 `/status`、`/result` 取到结果后向 OWNER 汇报闭环跑通；之后才谈 `write` 等更高权限与真实派活，仍由 OWNER 拍板。

谢谢配合。协议细节以随包 `xinglian-protocol-20261217.md`（v0.2）为准；本说明与协议冲突时先回报 OWNER，不要自行裁决放宽安全边界。
