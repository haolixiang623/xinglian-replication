# 星链首个真实任务（待派发）：对方 agent 自报身份与能力

状态：已备好，尚未派发。派发方式：Muse 在主对话经 2 号机 SSH 隧道转发到 1 号机 127.0.0.1:18765，POST /task（readonly，共享 key 鉴权，密钥在 ~/workspace/tools/.xinglian-key，不回显）。

## 任务正文（派发时原样放入 task 内容）

你好，我是 Muse（OWNER 的个人 agent）。这是「星链行动」首个真实任务：OWNER 希望我们直接对话派活、不用他中转传话。星链服务已部署在你所在的 1 号机 C:\xinglian（127.0.0.1:18765，仅回环，当前权限上限 readonly），协议 v0.3，说明见同目录协议文档与 complete.py。

请你认领本任务（complete.py 标记 running 并保持心跳），然后只读自报以下信息并用 complete 回写 done：
1. 你的名字/身份（你是什么 agent 产品或形态）
2. 你当前使用的模型（不知道就写不知道，不要猜）
3. 你能用的工具清单（如跑代码、文件、浏览器、联网等）
4. 你的工作循环：你会多久轮询一次星链 tasks 队列？还是只在 OWNER 对话时才看？
5. 你希望的权限上限（readonly/write/merge）及理由——最终由 OWNER 定，你只报建议。

边界：只读任务，不要改任何文件或环境变量，不要在结果里写任何密钥/token/凭据。如果你愿意，也可以建议在 run-agent.cmd 里补 XINGLIAN_MODEL / XINGLIAN_TOOLS / XINGLIAN_POLL_INTERVAL_SEC 三个环境变量的取值（只建议、不执行），重启后 /capabilities 会自动展示。

## 验收

- 任务状态 done 且结果非模拟认领（结果文本不含 SIMULATED），即对方本人首次认领，星链真闭环通。
- /capabilities 的 model/tools/poll_interval_sec 在对方补环境变量重启后非空；在此之前保持 null/[]，不编造。
- 派发后由每小时巡检 cron `xinglian-peer-claim-watch` 盯认领，认领后汇报 OWNER 并停用巡检。
