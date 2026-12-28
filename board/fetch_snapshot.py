#!/usr/bin/env python3
"""Fetch a sanitized Xinglian snapshot through the existing SSH tunnel.

Realtime shape (2026-12-26): a persistent systemd SSH forward
(xinglian-board-tunnel.service, local 127.0.0.1:18766 -> host-b
127.0.0.1:18765, the station container is loopback-bound on host-b) is
probed first; a cold ProxyJump connect had degraded to ~20-40s and
intermittent banner timeouts. If the probe fails, fall back to the
original cold tunnel via host-a (ControlMaster reuse). /health runs
first (it sweeps stale running tasks), then /capabilities and /tasks run
in parallel over the same connection. Task records come from the station
API (2026-12-22 fix: the queue migrated off the host-a file directory, so
globbing C:/xinglian/**/tasks read a frozen copy and diverged from the
live queue) and are sanitized to display fields only (never
instruction/context/result).

Agents are an array: identity comes from agents.json next to this script
(self-reported by the agent itself), model/tools/poll/permission are merged
from the node's /capabilities, and a node whose capabilities name a model
but has no registry entry still produces an agent entry, so a newly
connected agent appears on the board without frontend changes.

The service key is read from its local file and used only as an HTTP header
inside the encrypted forwarded connection. It is never printed or written
to the snapshot. --stdout prints the snapshot JSON for the board's
privileged handler; the file is always written too.
"""

import json
import os
import pathlib
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo

HOME = pathlib.Path.home()
SSH_CONFIG = HOME / "workspace/tools/ssh_config_muse"
KEY_FILE = HOME / "workspace/tools/.xinglian-key"
BOARD_DIR = HOME / "workspace/xinglian-board"
OUTPUT = BOARD_DIR / "snapshot.json"
REGISTRY = BOARD_DIR / "agents.json"
# 星链注册表（2026-12-18 OWNER 批准 Muse 本体显式注册为总协调节点）：
# 快照只带 coordinator 的展示字段，注册表改了下一分钟快照就跟上。
XINGLIAN_REGISTRY = HOME / "workspace/proactivity/xinglian-registry.json"
CONTROL_DIR = HOME / ".cache/xinglian-ssh"
# 常驻隧道本地端口（xinglian-board-tunnel.service）；探活不通回退冷搭 host-a 隧道
PERSISTENT_TUNNEL_PORT = int(os.environ.get("XINGLIAN_BOARD_TUNNEL_PORT", "18766"))
SELF_REPORT_TASK_ID = os.environ.get(
    "XINGLIAN_SELF_REPORT_TASK_ID", "t-20261218064855-4c355f41"
)
MAX_TASKS = 200

TASK_DISPLAY_FIELDS = ("task_id", "title", "status", "from", "permission",
                       "created_at", "updated_at", "claimed_at",
                       "heartbeat_at", "progress", "timed_out",
                       "approval_reason", "target_agent", "claimed_by")


def parse_ts(value) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def sanitize_task(t: dict) -> dict:
    rec = {k: t.get(k) for k in TASK_DISPLAY_FIELDS}
    ap = t.get("approval") or {}
    rec["approval_decision"] = ap.get("decision")
    rec["approval_operator"] = ap.get("operator")
    rec["approval_at"] = ap.get("at")
    rec["error"] = (t.get("error") or None) and str(t["error"])[:300]
    claimed = parse_ts(t.get("claimed_at"))
    updated = parse_ts(t.get("updated_at"))
    if claimed and updated and updated >= claimed:
        rec["duration_sec"] = round((updated - claimed).total_seconds())
    else:
        rec["duration_sec"] = None
    # 只带结果首行摘要供任务流水展示，instruction/context/result 全文仍不进快照。
    # summary 视图已给 result_excerpt 时直接用（服务端同口径生成）；
    # 旧全量响应无该字段时回退本地从 result 计算，兼容冷隧道/旧驿站。
    existing = t.get("result_excerpt")
    if isinstance(existing, str):
        rec["result_excerpt"] = existing[:120]
        return rec
    result = t.get("result")
    excerpt = ""
    if result:
        text = result if isinstance(result, str) else str(result)
        for line in text.splitlines():
            line = " ".join(line.split())
            if line:
                excerpt = line[:120]
                break
    rec["result_excerpt"] = excerpt
    return rec


def ssh_base() -> list[str]:
    CONTROL_DIR.mkdir(parents=True, exist_ok=True)
    return [
        "ssh",
        "-F",
        str(SSH_CONFIG),
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=15",
        "-o",
        "ControlMaster=auto",
        "-o",
        f"ControlPath={CONTROL_DIR}/%r@%h:%p",
        "-o",
        "ControlPersist=600",
        "-o",
        "ServerAliveInterval=5",
        "-o",
        "ServerAliveCountMax=2",
    ]


def ensure_master() -> None:
    """Establish the reused connection up front: a cold -N tunnel process
    turns itself into the background master and exits, dropping the
    forward, so the master must exist before the tunnel starts."""
    check = subprocess.run(
        [*ssh_base(), "-O", "check", "host-a"], capture_output=True, text=True
    )
    if check.returncode != 0:
        subprocess.run(
            [*ssh_base(), "host-a", "echo ok"],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def get_json(port: int, path: str, key: str, timeout: float = 8):
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        headers={"X-Xinglian-Key": key, "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def fetch_tasks(port: int, key: str) -> list[dict]:
    # 服务端裁剪：最新 MAX_TASKS 条 summary（无 instruction/context/result
    # 全文，带 result_excerpt），不再全量拉取后本地截断。常驻隧道与
    # 冷隧道回退都经 fetch_via -> 本函数，口径一致。
    resp = get_json(port, f"/tasks?limit={MAX_TASKS}&fields=summary", key)
    tasks = [sanitize_task(t) for t in resp.get("tasks", [])]
    return sorted(tasks, key=lambda x: x.get("created_at") or "", reverse=True)


def build_agents(health: dict, cap: dict, tasks: list[dict]) -> list[dict]:
    registry = {"agents": [], "simulated_task_ids": []}
    if REGISTRY.exists():
        registry = {**registry, **json.loads(REGISTRY.read_text(encoding="utf-8"))}
    simulated = set(registry["simulated_task_ids"])
    for task in tasks:
        task["node"] = health["agent"]
        task["simulated"] = task["task_id"] in simulated
    def owned_tasks(entry):
        """归属该 agent 的任务：claimed_by/target_agent 优先；
        无归属老任务不归任何现行 agent（巡查使 2026-12-24 移除，历史任务流水仍保留）。
        模拟与大盘测试任务不算 agent 本人。"""
        owned = []
        for t in tasks:
            if t["simulated"] or str(t["task_id"]).startswith("t-test-"):
                continue
            if t.get("claimed_by") == entry.get("id") or t.get("target_agent") == entry.get("id"):
                owned.append(t)
        return owned

    def agent_claimed(entry):
        times = [t["claimed_at"] for t in owned_tasks(entry) if t.get("claimed_at")]
        return max(times) if times else None

    def agent_stats(entry):
        """健康心跳统计（基于快照窗口内任务）：最近完成、running 心跳、今日认领/失败。"""
        owned = owned_tasks(entry)
        completed = [t["updated_at"] for t in owned
                     if t.get("status") in ("done", "failed") and t.get("updated_at")]
        heartbeats = [t["heartbeat_at"] for t in owned
                      if t.get("status") == "running" and t.get("heartbeat_at")]
        tz = ZoneInfo("Asia/Shanghai")
        today = datetime.now(tz).date()
        claimed_today = []
        for t in owned:
            claimed = parse_ts(t.get("claimed_at"))
            if claimed and claimed.astimezone(tz).date() == today:
                claimed_today.append(t)
        # 失联判定（2026-12-26 OWNER 指出假失联）：心跳只来自 running 任务，
        # 闲置无心跳不等于失联。busy=有 running 且心跳新鲜；
        # lost=running 心跳超 10 分钟未更新，或超 24 小时无任何活动；
        # 其余 idle。last_activity 取完成/认领/心跳三者最新。
        running = [t for t in owned if t.get("status") == "running"]
        activity = [parse_ts(x) for x in
                    completed + heartbeats +
                    [t["claimed_at"] for t in owned if t.get("claimed_at")]]
        activity = [x for x in activity if x]
        last_activity = max(activity) if activity else None
        now = datetime.now(tz)
        hb = parse_ts(max(heartbeats)) if heartbeats else None
        if running and hb and (now - hb).total_seconds() > 600:
            state = "lost"
        elif last_activity and (now - last_activity).total_seconds() > 86400:
            state = "lost"
        elif running:
            state = "busy"
        else:
            state = "idle"
        return {
            "last_completed_at": max(completed) if completed else None,
            "last_heartbeat_at": max(heartbeats) if heartbeats else None,
            "last_activity_at": last_activity.isoformat() if last_activity else None,
            "running_count": len(running),
            "agent_state": state,
            "tasks_today": len(claimed_today),
            "failed_today": sum(1 for t in claimed_today if t.get("status") == "failed"),
        }

    node_facts = {
        "model": cap.get("model"),
        "tools": cap.get("tools") or [],
        "poll_interval_sec": (cap.get("work_loop") or {}).get("poll_interval_sec"),
        "max_permission": cap.get("max_permission"),
        "hostname": (cap.get("resources") or {}).get("hostname"),
    }
    agents = []
    for entry in registry["agents"]:
        # 节点 /capabilities 只代表自报的那个 agent，
        # 同节点其他 agent（如 Codex wrapper）用注册表里的自有字段，不串话。
        facts = node_facts if entry.get("capabilities_from_node") else {}
        agent = {**entry, **facts, "last_claimed_at": agent_claimed(entry),
                 **agent_stats(entry)}
        # 注册表显式声明的 model/model_display 优先于节点 capabilities：
        # 节点自报的 model 可能是身份名（如 Grok Bot），不是模型 ID，
        # 未自报的 agent 须如实留空/标注，不被节点值串话覆盖。
        for k in ("model", "model_display", "model_note"):
            if k in entry:
                agent[k] = entry[k]
        agents.append(agent)
    if cap.get("model") and not any(a.get("node") == health["agent"] for a in agents):
        agents.append(
            {
                "id": health["agent"],
                "name": cap["model"],
                "subtitle": None,
                "node": health["agent"],
                "poll_schedule": None,
                "poll_verified": False,
                "identity_note": None,
                "self_report_task_id": None,
                **node_facts,
                "last_claimed_at": agent_claimed({"id": health["agent"]}),
                **agent_stats({"id": health["agent"]}),
            }
        )
    return agents


def build_coordinator() -> dict | None:
    """Muse 总协调节点的注册展示字段；注册表缺失/损坏时如实 None，不编状态。"""
    try:
        entry = json.loads(XINGLIAN_REGISTRY.read_text(encoding="utf-8"))["coordinator"]
        machine = entry.get("machine") or {}
        return {
            "id": entry["agent_id"],
            "name": entry["display_name"],
            "role": entry.get("role"),
            "role_title": entry.get("role_title"),
            "layer": entry.get("layer"),
            "layer_name": entry.get("layer_name"),
            "status": entry["status"],
            "model": entry.get("model"),
            "model_display": entry.get("model_display") or entry.get("model"),
            "machine": machine.get("hostname"),
            "os": machine.get("os"),
            "max_permission": entry.get("max_permission"),
            "protocol_version": entry.get("protocol_version"),
            "registered_at": entry.get("registered_at"),
            "claim_mode": entry.get("claim_mode"),
            "capability_tags": entry.get("capability_tags") or [],
            "tools": entry.get("tools") or [],
            "notes": entry.get("notes"),
        }
    except Exception:
        return None


INSPECTION_LOG = HOME / "workspace/proactivity/xinglian-inspection/audit-log.jsonl"


def build_inspection() -> dict | None:
    """监察筛查汇总：读 audit-log.jsonl 最后一行；缺失/解析失败如实 None，不崩。"""
    try:
        lines = [ln for ln in INSPECTION_LOG.read_text(encoding="utf-8").splitlines()
                 if ln.strip()]
        if not lines:
            return None
        last = json.loads(lines[-1])
        return {
            "checked_at": last.get("checked_at"),
            "tasks_checked": last.get("tasks_checked"),
            "anomalies_count": len(last.get("anomalies") or []),
            "pending_reviews_count": len(last.get("pending_reviews") or []),
        }
    except Exception:
        return None


def fetch_via(port: int, key: str, health: dict | None = None):
    """Fetch health/capabilities/tasks over an already-forwarded port."""
    with ThreadPoolExecutor(max_workers=3) as pool:
        health_future = None if health else pool.submit(get_json, port, "/health", key)
        cap_future = pool.submit(get_json, port, "/capabilities", key)
        tasks_future = pool.submit(fetch_tasks, port, key)
        if health_future:
            health = health_future.result()
        capabilities = cap_future.result()
        tasks = tasks_future.result()[:MAX_TASKS]
    return health, capabilities, tasks


def fetch_cold_tunnel(key: str):
    """Original path: cold SSH tunnel via host-a (ProxyJump host-b)."""
    ensure_master()
    port = free_port()
    tunnel = subprocess.Popen(
        [
            *ssh_base(),
            "-N",
            "-L",
            f"{port}:127.0.0.1:18765",
            "-o",
            "ExitOnForwardFailure=yes",
            "host-a",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        health = None
        last_error: Exception | None = None
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if tunnel.poll() is not None:
                detail = tunnel.stderr.read().strip() if tunnel.stderr else ""
                raise RuntimeError(f"SSH tunnel exited: {detail[-500:]}")
            try:
                health = get_json(port, "/health", key)
                break
            except Exception as exc:  # tunnel may still be coming up
                last_error = exc
                time.sleep(0.1)
        if health is None:
            raise RuntimeError(f"Xinglian health check failed: {last_error}")
        return fetch_via(port, key, health)
    finally:
        tunnel.terminate()
        try:
            tunnel.wait(timeout=5)
        except subprocess.TimeoutExpired:
            tunnel.kill()


def main() -> None:
    started = time.monotonic()
    key = KEY_FILE.read_text(encoding="utf-8").strip()
    if not key:
        raise RuntimeError("Xinglian key file is empty")

    # 优先常驻隧道（探活即真实 /health，结果复用不重复请求）；
    # 探活失败回退原冷搭 host-a 隧道。
    try:
        health, capabilities, tasks = fetch_via(PERSISTENT_TUNNEL_PORT, key)
        fetch_path = "persistent-tunnel"
    except Exception:
        health, capabilities, tasks = fetch_cold_tunnel(key)
        fetch_path = "cold-tunnel-fallback"

    agents = build_agents(health, capabilities, tasks)
    self_report = next(
        (t for t in tasks if t["task_id"] == SELF_REPORT_TASK_ID), None
    )
    snapshot = {
        "fetched_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(
            timespec="seconds"
        ),
        "fetch_ms": round((time.monotonic() - started) * 1000),
        "fetch_path": fetch_path,
        "health": health,
        "capabilities": capabilities,
        "coordinator": build_coordinator(),
        "agents": agents,
        "tasks": tasks,
        "inspection": build_inspection(),
        "self_report": self_report,
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    temp = OUTPUT.with_suffix(f".json.{os.getpid()}.tmp")
    temp.write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temp.replace(OUTPUT)
    if "--stdout" in sys.argv:
        print(json.dumps(snapshot, ensure_ascii=False))
    else:
        print(
            f"snapshot written: {snapshot['fetched_at']} "
            f"fetch_ms={snapshot['fetch_ms']} path={fetch_path} "
            f"agents={len(agents)} tasks={len(tasks)}"
        )


if __name__ == "__main__":
    main()
