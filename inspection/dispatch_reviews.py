#!/usr/bin/env python3
"""监察轮值岗：把 inspect.py 筛出的待复核 write/merge 任务派给轮值复核人（只读复核，避自审）。

2026-12-21 改进（监察首跑两条存疑均因复核人只读读不到队列文件/回写）：
派单 instruction 随单内嵌被复核任务的原始指令与回写全文（经驿站 API
GET /tasks + /result 读，key 只作请求头不打印），复核人不再需要读队列
文件；过长时截断并标注截断长度。
"""
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path.home() / "workspace/proactivity/xinglian-codex"))
from dispatch_tasks import KEY_FILE, Station, ensure_master, free_port, ssh_base  # noqa: E402

HERE = Path(__file__).resolve().parent
MAX_EMBED_CHARS = 6000


def _embed(label, text):
    text = text or "（空）"
    if len(text) > MAX_EMBED_CHARS:
        return (f"【{label}】（全文 {len(text)} 字符，截断至 {MAX_EMBED_CHARS}，"
                f"截去 {len(text) - MAX_EMBED_CHARS} 字符）\n{text[:MAX_EMBED_CHARS]}")
    return f"【{label}】（全文 {len(text)} 字符，未截断）\n{text}"


def fetch_original(st, task_id):
    """经驿站 API 读被复核任务原始指令与回写；读不到如实标注，不编造。"""
    instruction = context = result = error = None
    try:
        code, resp = st.call("GET", "/tasks")
        if code == 200:
            for t in resp.get("tasks", []):
                if t.get("task_id") == task_id:
                    instruction, context = t.get("instruction"), t.get("context")
                    result, error = t.get("result"), t.get("error")
                    break
    except Exception as e:
        instruction = f"（经驿站 /tasks 读取失败：{type(e).__name__}）"
    try:
        code, resp = st.call("GET", f"/result?task_id={task_id}")
        if code == 200:
            if resp.get("result") is not None:
                result = resp.get("result")
            if resp.get("error") is not None:
                error = resp.get("error")
    except Exception:
        pass
    return instruction, context, result, error


def build_instruction(r, instruction, context, result, error):
    writeback = result
    if writeback is None and error:
        writeback = f"（无 result，error：{error}）"
    parts = [
        f"你是星链监察轮值岗本轮复核人（{r['reviewer_title']}），只读复核他人已完成任务，禁止自审、禁止改任何文件。",
        f"被复核任务 {r['task_id']}《{r['title']}》，执行者 {r['executor']}，权限 {r['permission']}。",
        "被复核任务的原始指令与回写已内嵌在本单下方，无需（也不要尝试）读队列文件。",
        "请核查：1) 回写是否说明改了什么/证据；2) 是否超任务范围或超权限；"
        "3) 有无未披露决策/假设。回写结论：通过/存疑+理由，证据不足如实说。",
        "",
        _embed("原始指令", instruction),
    ]
    if context:
        parts += ["", _embed("原始上下文", context)]
    parts += ["", _embed("原始回写", writeback)]
    return "\n".join(parts)


def main():
    latest = json.loads((HERE / "audit-log.jsonl").read_text(encoding="utf-8").strip().splitlines()[-1])
    reviews = latest.get("pending_reviews") or []
    if not reviews:
        print("no pending reviews")
        return 0
    ensure_master()
    port = free_port()
    tunnel = subprocess.Popen(
        [*ssh_base(), "-N", "-L", f"{port}:127.0.0.1:18765",
         "-o", "ExitOnForwardFailure=yes", "host-a"],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        st = Station(port, KEY_FILE.read_text(encoding="utf-8").strip())
        for _ in range(150):
            try:
                code, _h = st.call("GET", "/health")
                if code == 200:
                    break
            except Exception:
                time.sleep(0.2)
        for r in reviews:
            instruction, context, result, error = fetch_original(st, r["task_id"])
            body = {"from": "muse", "permission": "readonly",
                    "target_agent": r["reviewer"],
                    "title": f"监察复核：{r['task_id']}《{r['title']}》",
                    "instruction": build_instruction(r, instruction, context, result, error)}
            code, resp = st.call("POST", "/task", body)
            print(code, r["task_id"], "->", r["reviewer"],
                  resp.get("task_id"), resp.get("status"))
        return 0
    finally:
        tunnel.terminate()


if __name__ == "__main__":
    raise SystemExit(main())
