# 星枢第13案：win1 本机并行拉起实测

> 子单标题：星枢第13案子单 B（调度席本机并行实测说明）

## 目的与边界

本说明记录调度席 `a6luna-win1` 收到指令后，在本机并行拉起两个互斥执行工作目录的实测口径。A/B 子片不改同一文件：A 只改 `tools/xingshu-win1-dispatcher/`，B 只改本 `docs/` 文件。该实测不是本体单，不向 `a6luna-win1` 派发新本体单，也不接触正在收口的本体任务；不花钱、不对外联系、不签约。

## 子客户端与互斥性

- A：`a6luna7-win1`，`run_id=t-20261231181947-aaec68a0-A`，只允许触碰 A 工作目录及 dispatcher 片。
- B：`a6luna8-win1`，`run_id=t-20261231181947-aaec68a0-B`，只允许触碰 B 工作目录及本 docs 片。
- 真实调用不可用时，使用本机客户端机制做等价 smoke；最终证据必须保留可核查 run_id、命令、cwd、PID、起止时间和退出码。
- `tools/xingshu-win1-dispatcher/dispatch.py launch` 先创建所有子进程，再回收输出，确保两个 start 时间重叠；不以串行调用冒充并行。

## 验收清单

1. 先 `acquire` 唯一租约，记录 holder、task_id、TTL、取得和到期时间。
2. 检查两个 spec 的 `cwd` 互不相同，且文件所有权互斥。
3. `launch` 记录两个 run_id 的 start/end；计算 `min(end)-max(start)>0` 的重叠秒数。
4. 正常结束必须 `release`；过期接管必须记录 timeout、circuit_breaker、接管/释放结果。
5. 回写带合并 commit、两个 run_id、重叠时间区间、租约事件路径、分发脚本路径和门禁结果。

运行证据在仓库外的证据目录中保存，仓库只保存机制和脱敏说明，不保存密钥、token、任务输出或运行快照。
