import base64, json, subprocess, sys
# usage: xinglian_dispatch.py dispatch <target> <perm> <title> <instruction_file>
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
    payload = {"from":"muse-ontology","title":title,"instruction":open(ifile).read(),
               "permission":perm,"target_agent":target}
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
