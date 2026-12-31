#!/usr/bin/env python3
"""Minimal, secret-free local dispatcher for the win1 scheduler seat.

The dispatcher deliberately launches only commands supplied by the caller. It
keeps lease and run evidence outside the repository and never reads a secret.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

LEASE_NAME = "scheduler-lease.json"
EVENTS_NAME = "lease-events.jsonl"
RUNS_NAME = "parallel-runs.jsonl"


def now() -> datetime:
    return datetime.now(timezone.utc)


def stamp(value: datetime | None = None) -> str:
    return (value or now()).isoformat().replace("+00:00", "Z")


def evidence_dir(path: str) -> Path:
    directory = Path(path).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def read_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError(f"expected object in {path}")
    return value


def acquire(args: argparse.Namespace) -> int:
    directory = evidence_dir(args.evidence_dir)
    lease_path = directory / LEASE_NAME
    events_path = directory / EVENTS_NAME
    acquired = now()
    expires = acquired + timedelta(seconds=args.ttl)
    lease = {
        "holder": args.holder,
        "acquired_at": stamp(acquired),
        "expires_at": stamp(expires),
        "ttl": args.ttl,
        "task_id": args.task_id,
    }
    try:
        fd = os.open(lease_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        try:
            existing = read_json(lease_path)
            expiry = datetime.fromisoformat(existing["expires_at"].replace("Z", "+00:00"))
        except (OSError, KeyError, TypeError, ValueError) as exc:
            append_jsonl(events_path, {"event": "circuit_breaker", "at": stamp(), "reason": "invalid_lease", "detail": str(exc)})
            raise SystemExit(f"active lease is unreadable: {lease_path}") from exc
        if expiry > now():
            append_jsonl(events_path, {"event": "acquire_denied", "at": stamp(), "existing": existing, "requested_holder": args.holder, "task_id": args.task_id})
            raise SystemExit(f"lease held by {existing.get('holder')} until {existing.get('expires_at')}")
        append_jsonl(events_path, {"event": "timeout", "at": stamp(), "expired_lease": existing, "task_id": args.task_id})
        append_jsonl(events_path, {"event": "circuit_breaker", "at": stamp(), "action": "remove_expired_lease_and_take_over", "task_id": args.task_id})
        lease_path.unlink(missing_ok=True)
        try:
            fd = os.open(lease_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError as exc:
            append_jsonl(events_path, {"event": "takeover_failed", "at": stamp(), "task_id": args.task_id})
            raise SystemExit("lease takeover lost an atomic race") from exc
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(lease, stream, ensure_ascii=False, sort_keys=True)
        stream.write("\n")
    append_jsonl(events_path, {"event": "acquired", "at": stamp(), **lease})
    print(json.dumps(lease, ensure_ascii=False, sort_keys=True))
    return 0


def release(args: argparse.Namespace) -> int:
    directory = evidence_dir(args.evidence_dir)
    lease_path = directory / LEASE_NAME
    events_path = directory / EVENTS_NAME
    if not lease_path.exists():
        append_jsonl(events_path, {"event": "release_missing", "at": stamp(), "holder": args.holder, "task_id": args.task_id})
        raise SystemExit("no active lease to release")
    lease = read_json(lease_path)
    if lease.get("holder") != args.holder or lease.get("task_id") != args.task_id:
        append_jsonl(events_path, {"event": "release_denied", "at": stamp(), "lease": lease, "holder": args.holder, "task_id": args.task_id})
        raise SystemExit("lease holder or task id does not match")
    lease_path.unlink()
    append_jsonl(events_path, {"event": "released", "at": stamp(), "lease": lease})
    print(json.dumps({"released_at": stamp(), "task_id": args.task_id}, ensure_ascii=False, sort_keys=True))
    return 0


def launch(args: argparse.Namespace) -> int:
    directory = evidence_dir(args.evidence_dir)
    lease_path = directory / LEASE_NAME
    events_path = directory / EVENTS_NAME
    try:
        lease = read_json(lease_path)
        expiry = datetime.fromisoformat(lease["expires_at"].replace("Z", "+00:00"))
    except (OSError, KeyError, TypeError, ValueError) as exc:
        append_jsonl(events_path, {"event": "launch_denied", "at": stamp(), "reason": "missing_or_invalid_lease", "holder": args.holder, "task_id": args.task_id})
        raise SystemExit("launch requires a valid acquired lease") from exc
    if lease.get("holder") != args.holder or lease.get("task_id") != args.task_id or expiry <= now():
        append_jsonl(events_path, {"event": "launch_denied", "at": stamp(), "reason": "lease_mismatch_or_expired", "lease": lease, "holder": args.holder, "task_id": args.task_id})
        raise SystemExit("launch holder/task does not own a live lease")
    spec_path = Path(args.spec_file).expanduser().resolve()
    with spec_path.open(encoding="utf-8") as stream:
        specs = json.load(stream)
    if not isinstance(specs, list) or len(specs) < 2:
        raise SystemExit("spec file must contain at least two client specs")
    processes: list[tuple[dict[str, Any], subprocess.Popen[str], str, str]] = []
    for spec in specs:
        if not isinstance(spec, dict) or not isinstance(spec.get("command"), list) or not spec["command"]:
            raise SystemExit("each spec needs a non-empty command array")
        run_id = str(spec.get("run_id") or f"local-{uuid.uuid4().hex[:12]}")
        cwd = str(Path(spec.get("cwd", ".")).expanduser().resolve())
        started = stamp()
        process = subprocess.Popen(spec["command"], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        processes.append((spec, process, run_id, started))
        append_jsonl(directory / RUNS_NAME, {"event": "started", "run_id": run_id, "client": spec.get("client", run_id), "cwd": cwd, "command": spec["command"], "started_at": started, "pid": process.pid})
    exit_code = 0
    for spec, process, run_id, started in processes:
        output, _ = process.communicate()
        ended = stamp()
        result = {"event": "ended", "run_id": run_id, "client": spec.get("client", run_id), "started_at": started, "ended_at": ended, "exit_code": process.returncode, "output": output}
        append_jsonl(directory / RUNS_NAME, result)
        print(json.dumps({key: result[key] for key in ("run_id", "client", "started_at", "ended_at", "exit_code")}, ensure_ascii=False, sort_keys=True))
        exit_code = exit_code or int(process.returncode or 0)
    return exit_code


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="Run mutually isolated local execution clients with lease evidence.")
    sub = root.add_subparsers(dest="command", required=True)
    acquire_parser = sub.add_parser("acquire", help="atomically acquire the scheduler lease")
    acquire_parser.add_argument("--evidence-dir", required=True)
    acquire_parser.add_argument("--holder", required=True)
    acquire_parser.add_argument("--task-id", required=True)
    acquire_parser.add_argument("--ttl", type=int, default=2700)
    acquire_parser.set_defaults(func=acquire)
    release_parser = sub.add_parser("release", help="release the scheduler lease and record it")
    release_parser.add_argument("--evidence-dir", required=True)
    release_parser.add_argument("--holder", required=True)
    release_parser.add_argument("--task-id", required=True)
    release_parser.set_defaults(func=release)
    launch_parser = sub.add_parser("launch", help="launch two or more local clients concurrently")
    launch_parser.add_argument("--evidence-dir", required=True)
    launch_parser.add_argument("--spec-file", required=True)
    launch_parser.add_argument("--holder", required=True)
    launch_parser.add_argument("--task-id", required=True)
    launch_parser.set_defaults(func=launch)
    return root


if __name__ == "__main__":
    parsed = parser().parse_args()
    sys.exit(parsed.func(parsed))
