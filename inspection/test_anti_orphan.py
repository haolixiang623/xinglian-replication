#!/usr/bin/env python3
"""防孤儿补丁最小模拟测试（2026-12-21 监察首跑收尾）。

对 codex/claude/gemini 三 wrapper 各验两条：
1) exe 路径失效（重新发现也找不到）时 process_one 不 claim，任务留 pending；
2) claim 后执行抛异常时回写 failed（带异常类型），不留 running 孤儿。
"""
import importlib.util
import os
import sys
import tempfile
from pathlib import Path

os.environ["XINGLIAN_DIR"] = tempfile.mkdtemp(prefix="xl-anti-orphan-")
CASES = [
    ("codex_agent", "xinglian-codex/codex_agent.py", "find_codex_exe", "run_codex", "codex-host-a"),
    ("claude_agent", "xinglian-claude/claude_agent.py", "find_claude_exe", "run_claude", "claude-code-host-a"),
    ("gemini_agent", "xinglian-gemini/gemini_agent.py", "find_gemini_exe", "run_gemini", "gemini-host-a"),
]
BASE = Path.home() / "workspace/proactivity"
failures = []

for name, rel, finder, runner, agent_id in CASES:
    spec = importlib.util.spec_from_file_location(name, BASE / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.log = lambda msg: None
    task = {"task_id": "t-sim-1", "status": "pending", "target_agent": agent_id,
            "permission": "readonly", "title": "sim", "instruction": "sim"}
    mod.load_tasks = lambda: [dict(task)]
    calls = []
    mod.complete = lambda tid, status, text=None: calls.append((tid, status, text)) or True

    # 1) exe 失效：finder 返回不存在路径，传入的旧 exe 也不存在
    setattr(mod, finder, lambda: r"C:\nonexistent\gone.exe")
    calls.clear()
    mod.process_one(r"C:\nonexistent\old.exe")
    ok1 = calls == []  # 未 claim，任务留 pending
    print(f"{name} exe-missing: complete_calls={calls} -> {'PASS' if ok1 else 'FAIL'}")
    if not ok1:
        failures.append(f"{name} exe-missing claimed")

    # 2) claim 后异常：exe 用真实存在的文件（本测试脚本），runner 抛 FileNotFoundError
    setattr(mod, finder, lambda: __file__)
    def boom(exe, task):
        raise FileNotFoundError("simulated exe vanished https://example.invalid/x")
    setattr(mod, runner, boom)
    if name == "codex_agent":
        mod.ensure_auth = lambda exe: True
    calls.clear()
    mod.process_one(__file__)
    statuses = [c[1] for c in calls]
    failed_text = next((c[2] or "" for c in calls if c[1] == "failed"), "")
    ok2 = statuses == ["claim", "failed"] and "FileNotFoundError" in failed_text \
        and "example.invalid" not in failed_text and "<url>" in failed_text
    print(f"{name} claim-then-exception: statuses={statuses} failed_text={failed_text!r} "
          f"-> {'PASS' if ok2 else 'FAIL'}")
    if not ok2:
        failures.append(f"{name} claim-then-exception")

print("RESULT", "ALL PASS" if not failures else f"FAILURES {failures}")
sys.exit(1 if failures else 0)
