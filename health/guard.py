#!/usr/bin/env python3
"""星链假在跑/假 done 防护（2026-12-28 复盘机制落地）。

四机制：
1. 验收认远端：write/merge 的 done 回写须带 PR 号或 commit，且经
   GitHub 核实已合并进 main；无证据/未合并标 suspect（存疑），不算完成。
2. 盯守口径（2026-12-28 OWNER 定）：执行超时约 25 分钟；心跳活且
   远端有产出（PR/分支）等跑完不改派；心跳停 >5 分钟、或超时仍
   无远端产出、或 pending >5 分钟未认领，自动改派空闲可派位并标
   原单 failed 防重复；同轮 >=3 位心跳同时停判基础设施故障，
   只报警不批量改派。远端核查失败（gh 不可用）不凭无产出改派。
3. 停用/只读通道派活拦截：注册表 dispatchable/can_merge/channel_status
   在 dispatch 工具与改派选位时校验（见 xinglian_dispatch.py）。
4. 三方对账：驿站状态 vs 大盘快照 vs 远端合并证据，不一致列出。
5. 验收证据（2026-12-28 试点）：派单带 evidence_type，done 回写无
   evidence_ref 标 unfinished（未完成），waived:<理由> 豁免。
7. 活动心跳（2026-12-29 盲区三招）：wrapper 心跳带 act: 输出/
   文件改动摘要，超时但近5分钟有活动等跑完，不误改派。
6. 任务分级（2026-12-28）：派单 task_level 与 evidence_type 一起必填
   L0批量（便宜免费池）/L1日常（general_first 主力）/L2攻坚（强模型席）
   /L3裁决（参议/副参议 readonly 评审）；L1 同题失败两次自动升 L2
   改派强模型席（同题只升一次，已 done/在途不升）。

用法：
  guard.py check [--dry-run]     # 心跳改派 + 假done核查 + 三方对账
  guard.py verify <task_id>      # 单查一单 done 证据
环境：XINGLIAN_GUARD_DRY_RUN=1 只报告不改派；XINGLIAN_REPO=owner/repo
默认核查仓 OWNER/ontology-base（标题含 T- 的本体单）；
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
EXEC_LIMIT_SEC = 25 * 60  # 执行超时线（约 25 分钟，wrapper 1500s 同档）
INFRA_STALE_AGENTS = 3
MAX_REDISPATCH_PER_RUN = 5
DEFAULT_REPO = os.environ.get("XINGLIAN_REPO", "OWNER/ontology-base")
# 改派选位偏好：可写主力优先，参议/评审不接编码
PREFER = ["codex-host-a", "agy2-host-a", "agy3-host-a", "codex-host-b",
          "wb-host-a", "gemini4-host-b", "gemini3-host-b", "gemini2-host-b",
          "grok-build-host-a", "grok-build2-host-a"]
# 分级选位/选模型（与 dispatch 拦截口径一致）
LEVEL_PREFER = {
    "L0": ["gemini4-host-b", "gemini3-host-b", "gemini2-host-b", "wb-host-a"],
    "L1": PREFER,
    "L2": ["agy-host-b", "agy2-host-a", "codex-host-a", "agy3-host-a", "codex-host-b"],
    "L3": ["codex2-host-a", "gemini-host-a"],
}
LEVEL_RE = re.compile(r"task_level:\s*(L[0-3])\b")


def task_level(task):
    lv = task.get("task_level")
    if lv in LEVEL_PREFER:
        return lv
    m = LEVEL_RE.search(task.get("instruction") or "")
    return m.group(1) if m else None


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


# ---- 机制2：心跳/超时/无产出自动改派 ----
REPO_HINTS = [("ai-sdlc-playbook", "OWNER/ai-sdlc-playbook"),
              ("xinglian-replication", "OWNER/xinglian-replication"),
              ("prompt-library", "OWNER/prompt-library"),
              ("meeting-hint", "OWNER/meeting-hint"),
              ("ontology", DEFAULT_REPO)]


def remote_output(task, cache):
    """远端产出核查：PR/分支名或标题含任务编号（如 T-229）。
    返回 (True/False/None, evidence)；None=核查不可用，不凭此改派。
    readonly 单不要求远端产出，返回 (True, 'readonly豁免')。"""
    if task.get("permission") not in ("write", "merge"):
        return True, "readonly不要求远端产出"
    text = (task.get("title") or "") + "\n" + (task.get("instruction") or "")
    tids = list(dict.fromkeys(re.findall(r"T-\d+", text)))
    if re.search(r"github\.com/[\w.-]+/[\w.-]+/pull/\d+",
                 (task.get("progress") or "") + (task.get("result") or "")):
        return True, "progress含PR链接"
    if not tids:
        return None, "无任务编号可核远端"
    repo = next((r for k, r in REPO_HINTS if k in text), DEFAULT_REPO)
    if repo not in cache:
        prs = gh_json([f"repos/{repo}/pulls?state=all&per_page=50",
                       "--jq", "[.[]|{n:.number,t:.title,h:.head.ref}]"])
        brs = gh_json([f"repos/{repo}/branches?per_page=100",
                       "--jq", "[.[].name]"])
        cache[repo] = (prs, brs)
    prs, brs = cache[repo]
    if prs is None and brs is None:
        return None, f"gh核查{repo}不可用"
    for tid in tids:
        for p in prs or []:
            if tid in (p.get("t") or "") or tid in (p.get("h") or ""):
                return True, f"{repo}#{p.get('n')} {p.get('h')}"
        for b in brs or []:
            if tid in b:
                return True, f"{repo}分支{b}"
    return False, f"{repo}无{'/'.join(tids)}的PR/分支"



ACT_RE = re.compile(r"act:out_lines=(\d+) out_bytes=(\d+) out_age=(-?\d+) "
                    r"files=(\d+) files_age=(-?\d+)")
ACT_RECENT_SEC = 5 * 60  # 最近输出/文件改动在 5 分钟内=还在干活


def activity_progress(task):
    """盲区三招（2026-12-29）：wrapper 心跳 progress 带 act: 摘要。
    返回 (True/False/None, evidence)：True=近5分钟有输出或文件改动，
    等跑完；False=有摘要但输出与改动都停超5分钟；None=无摘要（旧
    wrapper）回退远端产出判定。"""
    m = ACT_RE.search(task.get("progress") or "")
    if not m:
        return None, "心跳无act摘要"
    lines, _bytes, out_age, files, files_age = (int(x) for x in m.groups())
    ev = (f"act out_lines={lines} out_age={out_age}s "
          f"files={files} files_age={files_age}s")
    if 0 <= out_age <= ACT_RECENT_SEC:
        return True, ev + "（近5分钟有输出）"
    if files > 0 and 0 <= files_age <= ACT_RECENT_SEC:
        return True, ev + "（近5分钟有文件改动）"
    return False, ev + "（输出与改动均停超5分钟）"


def post_json(path, key, payload):
    body = json.dumps(payload, ensure_ascii=False).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:18766{path}", data=body,
        headers={"X-Xinglian-Key": key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def pick_target(tasks, registry, perm, exclude, level=None):
    busy = {t.get("claimed_by") for t in tasks if t.get("status") == "running"}
    for aid in LEVEL_PREFER.get(level, PREFER):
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
    stale, infra_agents, waiting = [], set(), []
    remote_cache = {}
    for t in tasks:
        if t.get("status") == "running":
            hb = parse_ts(t.get("heartbeat_at")) or parse_ts(t.get("claimed_at"))
            hb_age = (now - hb.astimezone(TZ)).total_seconds() if hb else None
            claimed = parse_ts(t.get("claimed_at")) or parse_ts(t.get("created_at"))
            elapsed = (now - claimed.astimezone(TZ)).total_seconds() if claimed else 0
            if hb_age is not None and hb_age > HB_LIMIT_SEC:
                stale.append((t, "running心跳停超5分钟"))
                infra_agents.add(t.get("claimed_by") or t.get("target_agent"))
            elif elapsed > EXEC_LIMIT_SEC:
                # 超时约25分钟：先看活动摘要（近5分钟有输出/文件改动
                # 等跑完，补本地未推分支盲区），再看远端产出；都无改派
                act, act_ev = activity_progress(t)
                if act:
                    waiting.append({"task_id": t.get("task_id"),
                                    "title": (t.get("title") or "")[:80],
                                    "agent": t.get("claimed_by") or t.get("target_agent"),
                                    "elapsed_min": round(elapsed / 60),
                                    "action": "wait-超时但心跳活动显示还在干活等跑完",
                                    "evidence": act_ev})
                    continue
                has_out, ev = remote_output(t, remote_cache)
                if act is False:
                    ev = act_ev + "；" + ev
                if has_out:
                    waiting.append({"task_id": t.get("task_id"),
                                    "title": (t.get("title") or "")[:80],
                                    "agent": t.get("claimed_by") or t.get("target_agent"),
                                    "elapsed_min": round(elapsed / 60),
                                    "action": "wait-心跳活且远端有产出等跑完",
                                    "evidence": ev})
                elif has_out is False:
                    stale.append((t, f"执行超25分钟且无远端产出（{ev}）"))
                else:
                    waiting.append({"task_id": t.get("task_id"),
                                    "title": (t.get("title") or "")[:80],
                                    "agent": t.get("claimed_by") or t.get("target_agent"),
                                    "elapsed_min": round(elapsed / 60),
                                    "action": "wait-远端核查不可用不凭无产出改派",
                                    "evidence": ev})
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
    redispatched_n = 0
    for t, why in stale:
        if redispatched_n >= MAX_REDISPATCH_PER_RUN:
            actions.append({"task_id": t.get("task_id"),
                            "title": (t.get("title") or "")[:80],
                            "agent": t.get("claimed_by") or t.get("target_agent"),
                            "why": why, "action": "defer-本轮改派上限下轮再处置"})
            continue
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
                             {item["agent"], t.get("target_agent")} | chosen,
                             level=task_level(t))
        if not target:
            item["action"] = "alert-only-无空闲可派位"
            actions.append(item); continue
        item["redispatch_to"] = target; chosen.add(target)
        if dry_run:
            item["action"] = "would-redispatch"; redispatched_n += 1
            actions.append(item); continue
        instr = (f"【自动改派】原单 {tid} {why}，先核远端 main/PR 是否已交付，"
                 f"已交付直接回写跳过防重复。\n\n" + (t.get("instruction") or t.get("title") or ""))
        try:
            r = post_json("/task", key, {
                "from": "muse-guard", "title": (t.get("title") or "") + "（心跳改派）",
                "instruction": instr, "permission": perm,
                "target_agent": target, "task_level": task_level(t) or "L1",
                "evidence_type": t.get("evidence_type")})
            new_id = (r.get("task") or r).get("task_id")
            post_json("/complete", key, {
                "task_id": tid, "status": "failed",
                "result": f"盯守自动改派 {target} 新单 {new_id}，原单作废防重复。\n"
                          "decisions: guard盯守口径(超时25分钟/心跳停或无产出5分钟改派)\n"
                          "assumptions: 心跳停或超时无远端产出=卡死\nskipped: 无"})
            item["action"] = "redispatched"; item["new_task_id"] = new_id
            redispatched_n += 1
            state["redispatched"][tid] = {"to": target, "new": new_id,
                                          "at": now.isoformat(timespec="seconds")}
            log({"at": now.isoformat(timespec="seconds"), "task_id": tid,
                 "action": "heartbeat-auto-redispatch",
                 "note": f"{item['agent']}「{item['title']}」{why}，改派 {target} {new_id}"})
        except Exception as e:
            item["action"] = f"error-{type(e).__name__}"
        actions.append(item)
    return {"stale_total": len(stale), "infra_suspected": infra,
            "exec_limit_min": EXEC_LIMIT_SEC // 60,
            "waiting": waiting, "actions": actions}


# ---- 机制6：L1 失败两次自动升 L2 ----
def escalation_sweep(tasks, key, registry, state, dry_run=False, now=None):
    """L1 同题（core_title）failed>=2、无 done/在途同题、未升过：
    自动升 L2 改派强模型席。返回 actions 列表。"""
    now = now or datetime.now(TZ)
    escalated = state.setdefault("escalated_l1_l2", {})
    groups = {}
    for t in tasks:
        if task_level(t) == "L1" and t.get("status") == "failed":
            groups.setdefault(core_title(t.get("title")), []).append(t)
    busy_cores = [core_title(t.get("title")) for t in tasks
                  if t.get("status") in ("done", "pending", "running")]
    actions = []
    for core, fails in groups.items():
        if len(fails) < 2 or core in escalated:
            continue
        if any(same_topic(core, c) for c in busy_cores):
            continue
        latest = max(fails, key=lambda t: t.get("created_at") or "")
        perm = latest.get("permission") or "readonly"
        exclude = {t.get("claimed_by") or t.get("target_agent") for t in fails}
        target = pick_target(tasks, registry, perm, exclude, level="L2")
        item = {"core_title": core[:80], "l1_failures": len(fails),
                "failed_ids": [t.get("task_id") for t in fails],
                "escalate_to_level": "L2", "redispatch_to": target}
        if not target:
            item["action"] = "alert-only-无空闲L2强模型席"
            actions.append(item); continue
        if dry_run:
            item["action"] = "would-escalate-L1x2->L2"
            actions.append(item); continue
        instr = (f"【L1失败两次自动升L2】同题 L1 已失败 {len(fails)} 次"
                 f"（{', '.join(item['failed_ids'])}），升 L2 攻坚。先核远端"
                 " main/PR 是否已交付，已交付直接回写跳过防重复；回写带 "
                 "evidence_ref。\n\n" + (latest.get("instruction") or latest.get("title") or ""))
        try:
            r = post_json("/task", key, {
                "from": "muse-guard",
                "title": (latest.get("title") or core) + "（L1升L2）",
                "instruction": instr, "permission": perm,
                "target_agent": target, "task_level": "L2",
                "evidence_type": latest.get("evidence_type")})
            new_id = (r.get("task") or r).get("task_id")
            item["action"] = "escalated-L1x2->L2"; item["new_task_id"] = new_id
            escalated[core] = {"to": target, "new": new_id,
                               "failures": len(fails),
                               "at": now.isoformat(timespec="seconds")}
            log({"at": now.isoformat(timespec="seconds"),
                 "task_id": latest.get("task_id"),
                 "action": "l1-failed-twice-escalate-l2",
                 "note": f"「{core[:60]}」L1失败{len(fails)}次升L2改派 {target} {new_id}"})
        except Exception as e:
            item["action"] = f"error-{type(e).__name__}"
        actions.append(item)
    return actions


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
    levels = {}
    for t in tasks:
        lv = task_level(t) or "ungraded"
        levels.setdefault(lv, {}).setdefault(t.get("status"), 0)
        levels[lv][t.get("status")] += 1
    return {"board": board_info, "board_mismatches": issues[:20],
            "suspect_done": suspect, "unfinished_no_evidence": unfinished,
            "task_levels": levels}


def check(dry_run=False):
    key = KEY_FILE.read_text(encoding="utf-8").strip()
    tasks, path = fetch_tasks(key)
    registry = load_registry()
    state = load_state()
    hb = heartbeat_sweep(tasks, key, registry, state, dry_run=dry_run)
    esc = escalation_sweep(tasks, key, registry, state, dry_run=dry_run)
    rec = reconcile(tasks, state)
    save_state(state)
    print(json.dumps({"checked_at": datetime.now(TZ).isoformat(timespec="seconds"),
                      "fetch_path": path, "dry_run": dry_run,
                      "heartbeat": hb, "escalation": esc, "reconcile": rec},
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
