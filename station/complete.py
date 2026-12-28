#!/usr/bin/env python3
"""本机 agent 回写任务结果（直接改文件版，与 POST /complete 二选一）v0.3。

与 agent.py 遵守同一把跨进程锁文件 + 同一状态机（终态不可变），
因此与 HTTP 回写并发也不会丢更新或覆盖终态。

用法:
  python complete.py <task_id> claim              # 原子认领：仅 pending->running，已被认领则失败（多 agent 防抢）
  python complete.py <task_id> running            # 认领/续跑（记 claimed_at/heartbeat_at）
  python complete.py <task_id> heartbeat ["进度"]  # 长任务续命
  python complete.py <task_id> done "结果文本"
  python complete.py <task_id> failed "错误原因"
  python complete.py <task_id> rejected "拒绝理由"
  python complete.py --list                       # 列出任务（running 标心跳年龄/STALE）
环境变量: XINGLIAN_TASKS_DIR（默认 ./tasks）、XINGLIAN_RUNNING_TIMEOUT_SEC（默认 1800，仅 --list 标 STALE 用）、
XINGLIAN_CLAIMED_BY（可选，认领者 agent id，首次认领写入 claimed_by 不覆盖）
"""
import contextlib
import json
import os
import re
import secrets
import sys
import time
from datetime import datetime
from pathlib import Path

TASKS_DIR = Path(os.environ.get("XINGLIAN_TASKS_DIR") or (Path(__file__).resolve().parent / "tasks"))
LOCK_FILE = TASKS_DIR / ".xinglian.lock"
TASK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TRANSITIONS = {
    "awaiting_approval": (),  # 待 OWNER 审批，本机认领不了（v0.5）
    "pending": ("running", "done", "failed", "rejected"),
    "running": ("running", "done", "failed", "rejected"),
    "done": (), "failed": (), "rejected": (),
}
LOCK_TIMEOUT_SEC = 5.0
LOCK_STALE_SEC = 30.0


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())


def parse_iso(s):
    if not isinstance(s, str) or not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None


@contextlib.contextmanager
def queue_lock():
    """与 agent.py 相同的跨进程锁文件协议（O_EXCL 抢占，>30s 破锁）。"""
    TASKS_DIR.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + LOCK_TIMEOUT_SEC
    fd = None
    while True:
        try:
            fd = os.open(LOCK_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()} {time.time():.0f}".encode())
            break
        except FileExistsError:
            try:
                age = time.time() - LOCK_FILE.stat().st_mtime
            except OSError:
                age = 0
            if age > LOCK_STALE_SEC:
                with contextlib.suppress(OSError):
                    LOCK_FILE.unlink()
                continue
            if time.time() > deadline:
                raise SystemExit("task queue lock busy, retry")
            time.sleep(0.002 + secrets.randbelow(8) / 1000)
    try:
        yield
    finally:
        os.close(fd)
        with contextlib.suppress(OSError):
            LOCK_FILE.unlink()


def save_task(task):
    p = TASKS_DIR / f"{task['task_id']}.json"
    tmp = TASKS_DIR / f".{task['task_id']}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(task, ensure_ascii=False, indent=2))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def do_list():
    try:
        timeout = float(os.environ.get("XINGLIAN_RUNNING_TIMEOUT_SEC", "1800"))
    except ValueError:
        timeout = 1800
    for p in sorted(TASKS_DIR.glob("*.json")):
        try:
            t = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            print(f"WARN corrupt task file skipped: {p.name} ({e})", file=sys.stderr)
            continue
        extra = ""
        if t.get("status") == "running":
            hb = parse_iso(t.get("heartbeat_at")) or parse_iso(t.get("updated_at"))
            if hb is not None:
                age = time.time() - hb
                extra = f"  heartbeat_age={age:.0f}s" + ("  STALE" if age > timeout else "")
            if t.get("progress"):
                extra += f"  progress={t['progress'][:60]}"
        print(f"{t.get('task_id')}  {str(t.get('status')):8}  [{t.get('permission')}] "
              f"{t.get('title')}  from={t.get('from')}{extra}")


def main():
    args = sys.argv[1:]
    if args == ["--list"]:
        do_list()
        return
    if len(args) < 2:
        raise SystemExit(__doc__)
    task_id, status = args[0], args[1]
    text = args[2] if len(args) > 2 else None
    if not TASK_ID_RE.match(task_id):
        raise SystemExit(f"invalid task_id: {task_id!r} (allowed: [A-Za-z0-9_-]{{1,64}})")
    if status not in ("claim", "running", "heartbeat", "done", "failed", "rejected"):
        raise SystemExit("status must be claim/running/heartbeat/done/failed/rejected")
    claimed_by = os.environ.get("XINGLIAN_CLAIMED_BY") or None
    if claimed_by is not None and not TASK_ID_RE.match(claimed_by):
        raise SystemExit("invalid XINGLIAN_CLAIMED_BY")
    p = TASKS_DIR / f"{task_id}.json"
    with queue_lock():
        if not p.exists():
            raise SystemExit(f"task not found: {task_id}")
        try:
            task = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise SystemExit(f"corrupt task file {p.name}: {e}（人工检查，不自动覆盖）")
        cur = task.get("status")
        if status == "heartbeat":
            if cur != "running":
                raise SystemExit(f"heartbeat requires running, current {cur}")
            task["heartbeat_at"] = now_iso()
            if text is not None:
                task["progress"] = text[:500]
        else:
            if status == "claim":
                # 原子认领：锁内仅 pending 可认领，第二个认领者直接失败不执行
                if cur != "pending":
                    raise SystemExit(f"claim failed: task is {cur}, not pending")
                status = "running"
            elif status not in TRANSITIONS.get(cur, ()):
                raise SystemExit(f"illegal transition {cur} -> {status}（终态不可变，改错开新任务）")
            task["status"] = status
            if claimed_by and not task.get("claimed_by"):
                task["claimed_by"] = claimed_by
            if status == "running":
                if cur == "pending":
                    task["claimed_at"] = now_iso()
                task["heartbeat_at"] = now_iso()
                if text is not None:
                    task["progress"] = text[:500]
            if status == "done" and text is not None:
                task["result"] = text
            if status in ("failed", "rejected") and text is not None:
                task["error"] = text
        task["updated_at"] = now_iso()
        save_task(task)
    print(f"{task_id} -> {status}")


if __name__ == "__main__":
    main()
