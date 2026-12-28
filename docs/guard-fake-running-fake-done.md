# 假在跑/假 done 防护机制（2026-12-28 复盘落地）

现象：任务显示在跑实为终态、心跳停、看板 ready 无认领、done 回写但远端无合并，
盯守只看状态与回写文本、三方不对账，数小时后才发现。

四机制（health/guard.py，long_task_watch 每轮调用）：
1. 验收认远端：merge 类 done 须带 PR 号/commit 且 GitHub 核实已合并进 main，
   无证据标 suspect_done 存疑，不算完成（运维/ping 类不报）。
2. 盯守口径（2026-12-28 定）：执行超时约 25 分钟；心跳活且远端有产出
   （PR/分支含任务编号）等跑完不改派；心跳停 >5min、超时无远端产出、
   或 pending >5min 未认领，自动改派空闲可派位、原单标 failed、
   指令含先核远端防重复；远端核查不可用不凭无产出改派，readonly 豁免产出要求；
   同轮 >=3 位心跳同停判基础设施故障只报警；pending >6h 陈旧单只报警；
   同一单只改派一次（guard_state 去重），每轮上限 5 单，选位分散。
3. 停用/只读拦截：注册表 dispatchable=false（停用/证书坏）禁派，
   can_merge=false（只读/无 deploy key）只接 readonly；
   tools/xinglian_dispatch.py 派活层拦截，XINGLIAN_FORCE=1 才强派。
4. 三方对账：驿站状态 vs 大盘快照 vs 远端合并证据，不一致每轮列出。

验证：dry-run 命中停用通道 pending 单；live 自动改派 2 单并被新执行官认领心跳新鲜；
派活拦截三例（停用/只读/无 key）均 exit 1；存疑 done 抓出 PR 未合并两例。
