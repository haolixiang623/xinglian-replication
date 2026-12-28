#!/usr/bin/env python3
"""驿站任务定期清理（OWNER 2026-12-26 指示：不要存太多，只保留最近）。

口径：驿站 tasks 目录只保留最近 RETAIN_DAYS 天；更老的终态任务
（done/failed/rejected）先打包归档到 /opt/xinglian/archive/（含全文）
再删除。pending/running/awaiting_approval 无论多老不删。
归档校验通过才删；全程持驿站同一把锁文件，避免与回写并发。
日志 append 到 /opt/xinglian/archive/cleanup.log（JSON 行）。
"""
import argparse, fcntl, json, os, re, sys, tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

TASKS_DIR = Path(os.environ.get("XINGLIAN_TASKS_DIR",
    "/opt/xinglian/xinglian-deploy-20261218/xinglian-agent-template/tasks"))
ARCHIVE_DIR = Path(os.environ.get("XINGLIAN_ARCHIVE_DIR", "/opt/xinglian/archive"))
RETAIN_DAYS = int(os.environ.get("XINGLIAN_RETAIN_DAYS", "14"))
TERMINAL = {"done", "failed", "rejected"}
TZ = timezone(timedelta(hours=8))


def parse_dt(s):
    if not s:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"):
        try:
            return datetime.strptime(str(s), fmt)
        except ValueError:
            pass
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=TZ)
    except ValueError:
        return None


def task_dt(path, task):
    dt = parse_dt(task.get("created_at")) or parse_dt(task.get("updated_at"))
    if dt:
        return dt
    m = re.match(r"t-(\d{14})-", path.name)
    if m:
        return datetime.strptime(m.group(1), "%Y%m%d%H%M%S").replace(tzinfo=TZ)
    return datetime.fromtimestamp(path.stat().st_mtime, TZ)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    now = datetime.now(TZ)
    cutoff = now - timedelta(days=RETAIN_DAYS)
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)

    lock_path = TASKS_DIR / ".xinglian.lock"
    lock_f = open(lock_path, "a+")
    fcntl.flock(lock_f, fcntl.LOCK_EX)
    try:
        files = sorted(TASKS_DIR.glob("t-*.json"))
        before = len(files)
        open_before = []
        candidates, corrupt = [], 0
        for p in files:
            try:
                t = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                corrupt += 1
                continue
            if t.get("status") not in TERMINAL:
                open_before.append(t.get("task_id"))
                continue
            if task_dt(p, t) < cutoff:
                candidates.append(p)

        archive_path, archived = None, 0
        if candidates and not args.dry_run:
            stamp = now.strftime("%Y%m%d-%H%M%S")
            archive_path = ARCHIVE_DIR / f"tasks-archive-{stamp}.tar.gz"
            with tarfile.open(archive_path, "w:gz") as tar:
                for p in candidates:
                    tar.add(p, arcname=p.name)
            # 校验归档可读且条数一致，才删源文件
            with tarfile.open(archive_path, "r:gz") as tar:
                names = tar.getnames()
            assert len(names) == len(candidates), (len(names), len(candidates))
            for p in candidates:
                p.unlink()
            archived = len(candidates)

        after = len(list(TASKS_DIR.glob("t-*.json")))
        record = {
            "at": now.isoformat(timespec="seconds"), "dry_run": args.dry_run,
            "retain_days": RETAIN_DAYS, "cutoff": cutoff.isoformat(timespec="seconds"),
            "before": before, "after": after, "candidates": len(candidates),
            "archived_deleted": archived, "corrupt_skipped": corrupt,
            "open_tasks_kept": len(open_before),
            "archive": str(archive_path) if archive_path else None,
            "archive_bytes": archive_path.stat().st_size if archive_path else None,
        }
        with open(ARCHIVE_DIR / "cleanup.log", "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        print(json.dumps(record, ensure_ascii=False))
    finally:
        fcntl.flock(lock_f, fcntl.LOCK_UN)
        lock_f.close()


if __name__ == "__main__":
    sys.exit(main())
