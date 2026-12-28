import base64, json, subprocess, sys
# usage: xinglian_dispatch.py dispatch <target> <perm> <title> <instruction_file> <evidence_type> <task_level>
# evidence_type: code-merged|doc-landed|review-conclusion|deploy-smoke|research-source|waived:<理由>
# task_level（与 evidence_type 一起必填，指令文件头可写 evidence_type:/task_level:）:
#   L0批量=机械/批量/搬运，便宜免费池（flash-lite/deepseek-flash 应急/wb），禁占评审席
#   L1日常=常规开发/评审，general_first 主力（luna/Neon/grok）；失败两次 guard 自动升 L2
#   L2攻坚=复杂/跨模块/疑难，强模型席（agy/codex，Neon High/reasoning high），禁便宜池
#   L3裁决=架构裁决/异构评审/终审，只派副参议（参议 codex2-host-a 已随ChatGPT到期下线2026-12-29）、readonly、evidence=review-conclusion
# 强派设 XINGLIAN_FORCE=1。
#        xinglian_dispatch.py status <task_id>
KEY = open("/home/hatch/workspace/tools/.xinglian-key").read().strip()
def run_ps(ps):
    p = subprocess.run(["ssh","-F","/home/hatch/workspace/tools/ssh_config_muse","host-a",
                        "powershell -NoProfile -Command -"], input=ps.encode(),
                       capture_output=True, timeout=120)
    out = p.stdout.decode(errors="replace")
    i = min([x for x in (out.find("{"), out.find("[")) if x >= 0], default=0)
    print(out[i:] if out else p.stderr.decode(errors="replace")[-500:])
if sys.argv[1] == "dispatch":
    target, perm, title, ifile = sys.argv[2:6]
    import difflib
    reg = json.load(open("/home/hatch/workspace/proactivity/xinglian-registry.json"))
    valid = [a["agent_id"] for a in reg["agents"]]
    if target not in valid:
        close = difflib.get_close_matches(target, valid, n=3)
        sys.exit(f"ERROR: target_agent '{target}' not in registry (task would never be claimed). Did you mean: {close or valid}")
    # 机制3（2026-12-28 复盘）：停用/只读通道派活拦截
    import os
    agent = next(a for a in reg["agents"] if a["agent_id"] == target)
    block = None
    if agent.get("dispatchable") is False:
        block = f"通道停用/不可派 channel_status={agent.get('channel_status')} {agent.get('dispatch_block_note','')}"
    elif perm in ("write", "merge") and agent.get("can_merge") is False:
        block = f"只读/无deploy key，不能接 {perm} 单（{agent.get('dispatch_block_note','')}）"
    if block and not os.environ.get("XINGLIAN_FORCE"):
        sys.exit(f"ERROR: 派活拦截 {target}: {block}。换空闲可写位，或确需强派设 XINGLIAN_FORCE=1")
    instr = open(ifile).read()
    import re
    EVIDENCE_TYPES = ("code-merged","doc-landed","review-conclusion","deploy-smoke","research-source")
    evidence_type = sys.argv[6] if len(sys.argv) > 6 else None
    if not evidence_type:
        m = re.search(r"(?m)^evidence_type:\s*(\S+.*)$", instr)
        evidence_type = m.group(1).strip() if m else None
    if not evidence_type:
        sys.exit("ERROR: evidence_type 与 task_level 一起必填，作第6/7参或指令文件头 evidence_type:/task_level:")
    if evidence_type not in EVIDENCE_TYPES and not evidence_type.startswith("waived:"):
        sys.exit(f"ERROR: evidence_type '{evidence_type}' 不合法，须为 {EVIDENCE_TYPES} 或 waived:<理由>")
    # 任务分级 L0-L3（2026-12-28）：与 evidence_type 一起必填
    LEVELS = ("L0","L1","L2","L3")
    task_level = sys.argv[7] if len(sys.argv) > 7 else None
    if not task_level:
        m = re.search(r"(?m)^task_level:\s*(L[0-3])\b", instr)
        task_level = m.group(1) if m else None
    if task_level not in LEVELS:
        sys.exit("ERROR: task_level 必填（L0批量/L1日常/L2攻坚/L3裁决），"
                 "作第7参或指令文件头 task_level: L1")
    CHEAP = {"gemini2-host-b","gemini3-host-b","gemini4-host-b","wb-host-a"}
    REVIEW = {"gemini-host-a"}  # codex2-host-a 2026-12-29 ChatGPT到期下线
    lvl_block = None
    if task_level == "L3":
        if target not in REVIEW:
            lvl_block = "L3裁决只派副参议（gemini-host-a；参议codex2已下线）"
        elif perm != "readonly":
            lvl_block = "L3裁决只接 readonly"
        elif evidence_type != "review-conclusion":
            lvl_block = "L3裁决 evidence_type 须 review-conclusion"
    elif target == "codex2-host-a":
        lvl_block = "参议已下线（ChatGPT到期），禁派 codex2-host-a"
    elif task_level == "L0" and target in REVIEW:
        lvl_block = "L0批量禁占评审席，走便宜免费池"
    elif task_level == "L2" and target in CHEAP:
        lvl_block = "L2攻坚禁便宜池（flash-lite/wb），派强模型席 agy/codex"
    if agent.get("degraded") and (task_level in ("L2","L3") or perm == "merge"):
        lvl_block = "degraded by latency mechanism: no key tasks (L2/L3/merge)"
    if lvl_block and not os.environ.get("XINGLIAN_FORCE"):
        sys.exit(f"ERROR: 分级拦截 {task_level}->{target}: {lvl_block}。确需强派设 XINGLIAN_FORCE=1")
    if "evidence_ref" not in instr:
        instr += (f"\n\n【验收证据】evidence_type: {evidence_type}。done 回写必须带一行 "
                  "evidence_ref: <合并commit/PR号|落仓路径|评审结论|冒烟结果|来源链接>，"
                  "空=未完成，不认口头 done（waived 须写理由）。\n")
    if perm in ("write", "merge") and "先建分支早推" not in instr:
        instr += ("\n【先建分支早推】write/merge 单开工先建任务分支并推远端"
                  "（空提交/骨架即可，分支名或 PR 标题带任务编号如 T-xxx），"
                  "再施工跑门禁；产出锚点先上远端，盯守才查得到、超时不误改派。"
                  "本地改动未推时心跳活动摘要兜底，但不替代早推。\n")
    instr += f"\n【任务分级】task_level: {task_level}（L0批量/L1日常/L2攻坚/L3裁决；L1失败两次自动升L2）\n"
    payload = {"from":"muse-ontology","title":title,"instruction":instr,
               "permission":perm,"target_agent":target,"evidence_type":evidence_type,
               "task_level":task_level}
    b64 = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode()).decode()
    run_ps(f"""
$body = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String('{b64}'))
$r = Invoke-RestMethod -Uri 'http://127.0.0.1:18765/task' -Method Post -ContentType 'application/json; charset=utf-8' -Headers @{{'X-Xinglian-Key'='{KEY}'}} -Body ([System.Text.Encoding]::UTF8.GetBytes($body))
$r | ConvertTo-Json -Compress""")
else:
    tid = sys.argv[2]
    run_ps(f"""
$all = (Invoke-RestMethod -Uri 'http://127.0.0.1:18765/tasks?limit=200' -Headers @{{'X-Xinglian-Key'='{KEY}'}}).tasks
$t = $all | Where-Object {{ $_.task_id -eq '{tid}' }}
if ($t) {{ $t | Select-Object task_id,status,claimed_by,heartbeat_at,result,error | ConvertTo-Json -Depth 3 }} else {{ 'NOT_FOUND' }}""")
