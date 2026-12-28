# 星链行动 · 最小 agent 服务模板 v0.4

Python 标准库实现，零第三方依赖。部署在 host-a，只绑本机，经 SSH 隧道被 Muse 直连派活。
协议全文见 `../xinglian-protocol-20261217.md`。

## 文件
- `agent.py` — HTTP 服务（/health、/capabilities、POST /task、GET /status、GET /result、POST /complete、POST /heartbeat）
- `complete.py` — 本机回写结果 / 心跳 / 列任务（`--list`）
- `client_example.py` — Muse 侧调用示例（ping 闭环）
- `tasks/` — 任务队列，一任务一 JSON 文件（另有 `.xinglian.lock` 锁文件，勿手动删正在用的）
- `tests/test_xinglian.py` — 回归测试（并发/恢复/权限/心跳），改模板先跑它

## 部署（host-a，PowerShell）
```powershell
$env:XINGLIAN_KEY="<与 OWNER 约定的共享密钥>"        # 必填，≥16 位随机串
$env:XINGLIAN_MAX_PERMISSION="readonly"            # readonly / write / merge，默认 readonly
$env:XINGLIAN_AGENT_NAME="<你的名字>"
$env:XINGLIAN_RUNNING_TIMEOUT_SEC="1800"           # 可选，running 无心跳超时回收阈值
$env:XINGLIAN_MODEL="<你的模型>"                    # 可选，/capabilities 自报，未设为 null
$env:XINGLIAN_TOOLS="shell,files,browser"          # 可选，逗号分隔，未设为空列表
$env:XINGLIAN_POLL_INTERVAL_SEC="60"               # 可选，自报轮询间隔，未设为 null
python agent.py --host 127.0.0.1 --port 18765
```
自测：`curl -H "X-Xinglian-Key: <共享密钥>" http://127.0.0.1:18765/health`

未设 key、权限上限或超时值非法时服务拒绝启动（fail-closed），先看启动报错。

## 工作循环（执行方）
1. `python complete.py --list` 看 pending 任务，读 `tasks/<task_id>.json` 的 instruction
2. 认领：`python complete.py <task_id> running`
3. 执行（不越任务声明的 permission；不够就 `rejected` 说明理由）
4. 长任务定期续命：`python complete.py <task_id> heartbeat "进度一句话"`（间隔 ≤ 超时阈值/3，默认每 60~300s；不心跳超 30 分钟会被服务端标 `failed`+`timed_out`）
5. 回写：`python complete.py <task_id> done "结果+证据"` 或 `failed "原因"`（终态不可改，写错开新任务）

## 安全红线
- 只绑 127.0.0.1 或内网地址，绝不暴露公网；访问走加密隧道
- 未设 XINGLIAN_KEY 服务拒绝启动
- 权限上限由部署方（OWNER）定，发送方不能自升

## 本地测试
```bash
python3 -m unittest discover -s tests -v
```
