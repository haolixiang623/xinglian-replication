# win1 本机调度分发器

`dispatch.py` 是一个仅使用 Python 标准库的最小本机分发器，供调度席在已经取得唯一租约后拉起两个或更多**互斥工作目录**中的客户端。它不连接驿站、不读取密钥、不把运行证据写入仓库；密钥/凭据仍由被调用客户端自己的安全通道提供。

## 唯一租约

```bash
python3 tools/xingshu-win1-dispatcher/dispatch.py acquire \
  --evidence-dir "$EVIDENCE_DIR" \
  --holder a6luna-win1 \
  --task-id t-20261231181947-aaec68a0 \
  --ttl 2700
```

租约文件为 `$EVIDENCE_DIR/scheduler-lease.json`，包含 `holder`、`acquired_at`、`expires_at`、`ttl`、`task_id`。事件追加到 `lease-events.jsonl`：包括取得、正常释放、过期判定、熔断接管和竞争失败。过期租约不会静默覆盖：先记录 `timeout` 与 `circuit_breaker`，再以原子创建接管。

完成后必须释放：

```bash
python3 tools/xingshu-win1-dispatcher/dispatch.py release \
  --evidence-dir "$EVIDENCE_DIR" \
  --holder a6luna-win1 \
  --task-id t-20261231181947-aaec68a0
```

## 并行拉起

准备一个**不入仓**的 JSON spec；每项必须指定不同的 `cwd`，并且只触碰该工作目录允许的文件片：

```json
[
  {"client":"a6luna7-win1", "run_id":"t-20261231181947-aaec68a0-A", "cwd":"/private/worktrees/A", "command":["./run-slice-a.sh"]},
  {"client":"a6luna8-win1", "run_id":"t-20261231181947-aaec68a0-B", "cwd":"/private/worktrees/B", "command":["./run-slice-b.sh"]}
]
```

```bash
python3 tools/xingshu-win1-dispatcher/dispatch.py launch \
  --evidence-dir "$EVIDENCE_DIR" \
  --spec-file /private/specs/t-20261231181947-aaec68a0.json
```

`launch` 先创建全部子进程，再逐个回收，因此 start 时间重叠；`parallel-runs.jsonl` 记录每个 `run_id` 的起止时间、PID、工作目录、命令和退出码。输出只打印 run_id/client/timestamps/exit_code 摘要，完整输出留在证据目录。spec、证据目录和客户端凭据都应在仓库外。

本实测的 A/B 子片分别约束为：A 只改 `tools/xingshu-win1-dispatcher/`，B 只改 `docs/`。真实跨席客户端若不可用，可用本机客户端命令替代，但最终回写必须列出可核查的 `run_id` 与起止时间。
