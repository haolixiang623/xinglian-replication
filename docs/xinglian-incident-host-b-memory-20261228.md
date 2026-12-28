# 事故经验：host-b 内存被失控测试进程打爆（2026-12-28）

## 现象

- 2026-12-28 18:16 起，驿站接口 `/tasks` 返回 503、带 key 的 `/health` 超时；
  新 SSH 连 host-b（2 号机）三次 banner exchange 超时，host-a 经 ProxyJump 同样超时。
- 已有大盘常驻隧道（127.0.0.1:18766）仍通，无 key `/health` 返回 401——
  说明隧道与驿站进程本身活着，是整机被拖死，不是通道断了。
- 影响：星链派活/大盘任务数据、盯守核实全部受阻，持续约 13 分钟（18:16–18:29）。

## 根因

- codex-host-b 容器内一个孤儿 `node (vitest 1)` 进程（工作目录
  ontology-base-T-169/frontend，父进程已变成 wrapper）RSS 涨到 **1.6GB**，
  占整机内存 39.6%（host-b 总共只有约 4GB）。
- 整机 swap 用掉 3.76/4.1GB，vmstat si/so 每秒数千页、IO wait 66–83%，
  load average 冲到 21 / 29 / 20。
- 驿站容器 `xinglian` 本身一直 Up，但 CPU/IO 被 swap 拖死：`/health`
  因任务队列锁超时回 503「task queue busy」，连不碰锁的 `/capabilities`
  都要 12–16 秒；新 SSH 连接同样被饿死、banner 超时。

## 处置

1. **不重启唯一仍通的隧道**：新 SSH 建不起来时重启 board-tunnel 会丢掉
   唯一通道，先保通道再查根因。
2. 对失控 vitest 先 SIGTERM（无效），再 SIGKILL，释放 1.6GB
   （残留 zombie，RSS 0，wrapper 未回收但不占资源）。
3. 未重启驿站容器、未重启 board-tunnel。
4. 恢复验证（18:29）：`/health` 200（0.51s）、`/tasks?limit=200&fields=summary`
   200（0.82s，200 条）、新 SSH 2.9s 通、内存 available 0.9GB → 2.57GB、
   1 分钟 load 21 → 6.75 回落、积压任务开始被认领。

## 治本（OWNER 2026-12-28 批准「加」）

- codex-host-b 容器加内存硬顶：`--memory=1536m --memory-swap=1536m`
  （1.5GiB、禁 swap）。理由：host-b 整机 3.9GB，留约 2.4GB 给驿站、本体、
  其他工程师；与其他 xinglian-agent 容器现行 1.5GiB 口径一致。
  超限只在容器内 OOM，不再拖爆整机 swap。
- `docker update` 热生效未重启，在跑任务未杀；systemd unit
  `xinglian-codex-host-b.service` ExecStart 同步加参数（备份
  `.bak-20261228-memlimit`），daemon-reload，重启不丢。
- 验证：inspect Memory=MemorySwap=1610612736（1.5GiB）、stats
  340.7MiB / 1.5GiB、服务 active、驿站 `/health` 200（0.045s）。
- 提交：`0ae7cd6 codex-host-b: cap container memory at 1536m (no swap) to protect host-b`。

## 教训（复利规矩）

1. **容器必加 memory limit**：host-b 这类小内存机器上跑 agent 的容器，
   新建时就带 `--memory` + `--memory-swap=同值`（禁 swap），
   上限按整机预算分配，不给无上限容器留活口。本次其他无上限容器未动，
   后续逐个补。
2. **重型测试限 worker**：vitest 等前端测试在小机器上必须限并行
   （如限制 vitest worker 数），合法峰值应控制在容器上限内；
   超限 OOM 后改派/限 worker 重跑，不要放宽上限硬扛。
3. **孤儿进程回收**：wrapper 要回收子进程（本次 zombie 残留）；
   任务超时/被杀后检查其子进程树是否还在吃资源，孤儿进程是
   「任务已结束、资源没释放」的典型来源。
4. **swap 监控**：swap 用量是整机被拖死的先行指标。盯守应关注
   swap 占用与 load，swap 持续高位（本次事后仍占约 3.1GB 未释放，
   随进程回收）时提前预警，不要等驿站 503 才发现。
5. **故障定位顺序**：驿站 503 + SSH 超时先查整机资源（内存/swap/load），
   不要先怀疑驿站代码或隧道；已有隧道通、无 key 401 正常 =
   进程活着、整机饿死。保唯一通道，不盲目重启。
