#!/usr/bin/env python3
"""星链假在跑/假 done 防护（2026-12-28 复盘机制落地）。

四机制：
1. 验收认远端：write/merge 的 done 回写须带 PR 号或 commit，且经
   GitHub 核实已合并进 main；无证据/未合并标 suspect（存疑），不算完成。
2. 心跳超 5 分钟自动改派：running 心跳 >5 分钟无更新、或 pending
   >5 分钟未认领，自动改派空闲可派位并标原单 failed 防重复；
   同轮 >=3 位心跳同时停判基础设施故障，只报警不批量改派。
3. 停用/只读通道派活拦截：注册表 dispatchable/can_merge/channel_status
   在 dispatch 工具与改派选位时校验（见 xinglian_dispatch.py）。
4. 三方对账：驿站状态 vs 大盘快照 vs 远端合并证据，不一致列出。
5. 验收证据（2026-12-28 试点）：派单带 evidence_type，done 回写无
   evidence_ref 标 unfinished（未完成），waived:<理由> 豁免。

用法：
  guard.py check [--dry-run]     # 心跳改派 + 假done核查 + 三方对账
  guard.py verify <task_id>      # 单查一单 done 证据
环境：XINGLIAN_GUARD_DRY_RUN=1 只报告不改派；XINGLIAN_REPO=owner/repo
默认核查仓 OWNER/REPO（标题含 T- 的本体单）；
结果文本里出现其他仓 PR 链接时按链接仓核。
"""
import json, os, pathlib, re, subprocess, sys, urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from health_ledger import fetch_tasks, parse_ts, KEY_FILE  # noqa: E402
from stale_pending_sweep import core_title, same_topic  # noqa: E402

BASE = pathlib.Path(__file__).resolve().parent
HOME = pathlib.Path.home()
REGISTRY = HOME / "workspace/proactivity/xinglian-registry.json"
BOARD_SNAPSHOT = HOME / "workspace/xinglian-board/snapshot.json"
STATE = BASE / "guard_state.json"
LOG = BASE / "interventions.jsonl"
TZ = ZoneInfo("Asia/Shanghai")
HB_LIMIT_SEC = 5 * 60
PENDING_LIMIT_SEC = 5 * 60
INFRA_STALE_AGENTS = 3
MAX_REDISPATCH_PER_RUN = 5
DEFAULT_REPO = os.environ.get("XINGLIAN_REPO", "OWNER/REPO")
# 改派选位偏好：可写主力优先，参议/评审不接编码
PREFER = ["codex-host-a", "agy2-host-a", "agy3-host-a", "codex-host-b",
          "wb-host-a", "gemini4-host-b", "gemini3-host-b", "gemini2-host-b",
          "grok-build-host-a", "grok-build2-host-a"]


def load_registry():
    reg = json.loads(REGISTRY.read_text(encoding="utf-8"))
    return {a["agent_id"]: a for a in reg.get("agents", [])}


def dispatch_block_reason(agent, perm):
    """机制3：停用/只读/无合并能力拦截。返回 None=可派。"""
    if agent is None:
        return "不在注册表"
    if agent.get("dispatchable") is False:
        return f"通道停用/不可派（{agent.get('channel_status','')} {agent.get('dispatch_block_note','')}）".strip()
    if perm in ("write", "merge") and agent.get("can_merge") is False:
        return f"只读/无 deploy key，不能接 {perm} 单"
    # tools 标注不作硬拦：wb/claude wrapper write 档实为可写，标注误导；
    # 只读以 can_merge=false 为准（副参议/学习工程师）。
    return None


def load_state():
    if STATE.exists():
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"redispatched": {}, "verified_done": {}}


def save_state(s):
    STATE.write_text(json.dumps(s, ensure_ascii=False, indent=2) + "\n",
                     encoding="utf-8")


def log(rec):
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


# ---- 机制1：验收认远端 ----
PR_RE = re.compile(r"(?:github\.com/([\w.-]+/[\w.-]+)/pull/|PR\s*#|#)(\d{1,6})\b")
SHA_RE = re.compile(r"\b([0-9a-f]{7,40})\b")


def gh_json(args):
    p = subprocess.run(["gh", "api", *args], capture_output=True,
                       text=True, timeout=60)
    if p.returncode != 0:
        return None
    try:
        return json.loads(p.stdout)
    except Exception:
        return None


def verify_done(task, cache=None):
    """done 证据核查。返回 dict: verdict verified|suspect|not_applicable。"""
    perm = task.get("permission")
    if task.get("status") != "done" or perm not in ("write", "merge"):
        return {"verdict": "not_applicable"}
    text = (task.get("result") or "") + "\n" + (task.get("title") or "")
    tid = task.get("task_id")
    if cache is not None and tid in cache:
        c = cache[tid]
        at = parse_ts(c.get("checked_at"))
        if c.get("verdict") == "verified" or (
                at and (datetime.now(TZ) - at.astimezone(TZ)).total_seconds() < 3600):
            return c
    prs = [(m.group(1) or DEFAULT_REPO, int(m.group(2)))
           for m in PR_RE.finditer(text)]
    # 过滤任务编号式 #123 误报：只认 PR 语境或链接
    prs = list(dict.fromkeys((r, n) for r, n in prs if n >= 10))
    evidence, merged = [], False
    for repo, num in prs[:3]:
        d = gh_json([f"repos/{repo}/pulls/{num}",
                     "--jq", "{state:.state,merged:.merged,sha:.merge_commit_sha}"])
        if d:
            evidence.append(f"{repo}#{num} state={d.get('state')} merged={d.get('merged')}")
            merged = merged or bool(d.get("merged"))
    if not merged:
        # commit 证据：sha 须在 main 历史里（compare ahead_by==0 且 status identical/behind）
        for sha in SHA_RE.findall(text)[:5]:
            if len(sha) < 7 or sha.isdigit():
                continue
            d = gh_json([f"repos/{DEFAULT_REPO}/compare/main...{sha}",
                         "--jq", "{status:.status,ahead:.ahead_by}"])
            if d and d.get("status") in ("identical", "behind"):
                evidence.append(f"commit {sha[:10]} 在 main 历史内")
                merged = True
                break
            elif d:
                evidence.append(f"commit {sha[:10]} compare={d.get('status')} ahead={d.get('ahead')}")
    out = {"verdict": "verified" if merged else "suspect",
           "evidence": evidence or ["回写无 PR 号/commit 证据"]}
    if cache is not None:
        out["checked_at"] = datetime.now(TZ).isoformat(timespec="seconds")
        cache[tid] = out
    return out


EVIDENCE_TYPE_RE = re.compile(r"evidence_type:\s*([\w-]+(?::[^\n。]+)?)")
EVIDENCE_REF_RE = re.compile(r"(?m)^evidence_ref:\s*(\S.*)$")


def evidence_check(task):
    """验收证据核查。返回 None=通过/不适用，否则 unfinished 详情。"""
    if task.get("status") != "done":
        return None
    etype = task.get("evidence_type")
    if not etype:
        m = EVIDENCE_TYPE_RE.search(task.get("instruction") or "")
        etype = m.group(1).strip() if m else None
    if not etype or etype.startswith("waived"):
        return None  # 试点前旧单/已豁免不追溯
    m = EVIDENCE_REF_RE.search(task.get("result") or "")
    if m and m.group(1).strip() not in ("无", "none", "None", "-"):
        return None
    return {"task_id": task.get("task_id"),
            "agent": task.get("claimed_by") or task.get("target_agent"),
            "title": (task.get("title") or "")[:80],
            "evidence_type": etype, "verdict": "unfinished-无evidence_ref"}


# ---- 机制2：心跳超限自动改派 ----
def post_json(path, key, payload):
    body = json.dumps(payload, ensure_ascii=False).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:18766{path}", data=body,
        headers={"X-Xinglian-Key": key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def pick_target(tasks, registry, perm, exclude):
    busy = {t.get("claimed_by") for t in tasks if t.get("status") == "running"}
    for aid in PREFER:
        if aid in exclude or aid in busy:
            continue
        if dispatch_block_reason(registry.get(aid), perm):
            continue
        return aid
    for aid, a in registry.items():
        if aid in exclude or aid in busy:
            continue
        if a.get("dispatch_tier") != "general_first":
            continue
        if not dispatch_block_reason(a, perm):
            return aid
    return None


def heartbeat_sweep(tasks, key, registry, state, dry_run=False, now=None):
    now = now or datetime.now(TZ)
    stale, infra_agents = [], set()
    for t in tasks:
        if t.get("status") == "running":
            hb = parse_ts(t.get("heartbeat_at")) or parse_ts(t.get("claimed_at"))
            if hb and (now - hb.astimezone(TZ)).total_seconds() > HB_LIMIT_SEC:
                stale.append((t, "running心跳超5分钟"))
                infra_agents.add(t.get("claimed_by") or t.get("target_agent"))
        elif t.get("status") == "pending":
            created = parse_ts(t.get("created_at"))
            age = (now - created.astimezone(TZ)).total_seconds() if created else 0
            if PENDING_LIMIT_SEC < age <= 6 * 3600:
                stale.append((t, "pending超5分钟未认领"))
            elif age > 6 * 3600:
                stale.append((t, "pending超6小时陈旧单只报警"))
    infra = len(infra_agents) >= INFRA_STALE_AGENTS
    actions = []
    chosen = set()
    done_cores = [core_title(t.get("title")) for t in tasks
                  if t.get("status") == "done"]
    for t, why in stale[:MAX_REDISPATCH_PER_RUN]:
        tid = t.get("task_id")
        item = {"task_id": tid, "title": (t.get("title") or "")[:80],
                "agent": t.get("claimed_by") or t.get("target_agent"),
                "why": why}
        if tid in state["redispatched"]:
            item["action"] = "skip-已改派过防重复"
            actions.append(item); continue
        if "陈旧单只报警" in why:
            item["action"] = "alert-only-陈旧pending待人工/回收机制"
            actions.append(item); continue
        if infra and t.get("status") == "running":
            item["action"] = "alert-only-多位心跳同停疑基础设施"
            actions.append(item); continue
        core = core_title(t.get("title"))
        if any(same_topic(core, c) for c in done_cores):
            item["action"] = "skip-同题已done防重复"
            actions.append(item); continue
        perm = t.get("permission") or "readonly"
        target = pick_target(tasks, registry, perm,
                             {item["agent"], t.get("target_agent")} | chosen)
        if not target:
            item["action"] = "alert-only-无空闲可派位"
            actions.append(item); continue
        item["redispatch_to"] = target; chosen.add(target)
        if dry_run:
            item["action"] = "would-redispatch"
            actions.append(item); continue
        instr = (f"【自动改派】原单 {tid} {why}，先核远端 main/PR 是否已交付，"
                 f"已交付直接回写跳过防重复。\n\n" + (t.get("instruction") or t.get("title") or ""))
        try:
            r = post_json("/task", key, {
                "from": "muse-guard", "title": (t.get("title") or "") + "（心跳改派）",
                "instruction": instr, "permission": perm,
                "target_agent": target})
            new_id = (r.get("task") or r).get("task_id")
            post_json("/complete", key, {
                "task_id": tid, "status": "failed",
                "result": f"心跳超限自动改派 {target} 新单 {new_id}，原单作废防重复。\n"
                          "decisions: guard 心跳5分钟规则\nassumptions: 心跳停=通道卡死\nskipped: 无"})
            item["action"] = "redispatched"; item["new_task_id"] = new_id
            state["redispatched"][tid] = {"to": target, "new": new_id,
                                          "at": now.isoformat(timespec="seconds")}
            log({"at": now.isoformat(timespec="seconds"), "task_id": tid,
                 "action": "heartbeat-auto-redispatch",
                 "note": f"{item['agent']}「{item['title']}」{why}，改派 {target} {new_id}"})
        except Exception as e:
            item["action"] = f"error-{type(e).__name__}"
        actions.append(item)
    return {"stale_total": len(stale), "infra_suspected": infra,
            "actions": actions}


# ---- 机制4：三方对账 ----
def reconcile(tasks, state, now=None):
    now = now or datetime.now(TZ)
    issues = []
    # 驿站 vs 大盘快照
    try:
        snap = json.loads(BOARD_SNAPSHOT.read_text(encoding="utf-8"))
        snap_tasks = {t.get("task_id"): t for t in snap.get("tasks", [])}
        snap_at = snap.get("generated_at") or snap.get("fetched_at") or snap.get("snapshot_at")
        for t in tasks:
            st = snap_tasks.get(t.get("task_id"))
            if st and st.get("status") != t.get("status"):
                issues.append({"kind": "board-mismatch", "task_id": t.get("task_id"),
                               "station": t.get("status"), "board": st.get("status"),
                               "title": (t.get("title") or "")[:60]})
        board_info = {"snapshot_at": snap_at, "board_tasks": len(snap_tasks)}
    except Exception as e:
        board_info = {"error": type(e).__name__}
    # 驿站 done vs 远端合并（近48h write/merge done）
    suspect = []
    cache = state.setdefault("verified_done", {})
    for t in tasks:
        if t.get("status") != "done" or t.get("permission") != "merge":
            continue
        if not re.search(r"合并|main|T-\d+", t.get("title") or ""):
            continue  # 运维/ping类merge单无PR属正常，不报存疑
        done_at = parse_ts(t.get("updated_at")) or parse_ts(t.get("completed_at"))
        if done_at and (now - done_at.astimezone(TZ)) > timedelta(hours=24):
            continue
        v = verify_done(t, cache)
        if v["verdict"] == "suspect":
            suspect.append({"task_id": t.get("task_id"),
                            "agent": t.get("claimed_by") or t.get("target_agent"),
                            "title": (t.get("title") or "")[:80],
                            "evidence": v["evidence"]})
    unfinished = [u for t in tasks
                  if (u := evidence_check(t)) is not None]
    return {"board": board_info, "board_mismatches": issues[:20],
            "suspect_done": suspect, "unfinished_no_evidence": unfinished}


def check(dry_run=False):
    key = KEY_FILE.read_text(encoding="utf-8").strip()
    tasks, path = fetch_tasks(key)
    registry = load_registry()
    state = load_state()
    hb = heartbeat_sweep(tasks, key, registry, state, dry_run=dry_run)
    rec = reconcile(tasks, state)
    save_state(state)
    print(json.dumps({"checked_at": datetime.now(TZ).isoformat(timespec="seconds"),
                      "fetch_path": path, "dry_run": dry_run,
                      "heartbeat": hb, "reconcile": rec},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "verify":
        key = KEY_FILE.read_text(encoding="utf-8").strip()
        tasks, _ = fetch_tasks(key)
        t = next((x for x in tasks if x.get("task_id") == sys.argv[2]), None)
        print(json.dumps(verify_done(t) if t else {"error": "NOT_FOUND"},
                         ensure_ascii=False))
    else:
        check(dry_run="--dry-run" in sys.argv or
              bool(os.environ.get("XINGLIAN_GUARD_DRY_RUN")))
