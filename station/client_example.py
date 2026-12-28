#!/usr/bin/env python3
"""Muse 侧调用示例（经 SSH 隧道转发到 host-a后，本地访问 127.0.0.1:18765）。

  XINGLIAN_KEY=<共享密钥> python client_example.py
"""
import json
import os
import time
import urllib.request

BASE = os.environ.get("XINGLIAN_BASE", "http://127.0.0.1:18765")
KEY = os.environ["XINGLIAN_KEY"]


def call(method, path, body=None):
    req = urllib.request.Request(
        BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-Xinglian-Key": KEY, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


print(call("GET", "/health"))
code, resp = call("POST", "/task", {
    "from": "muse",
    "title": "连通性测试",
    "instruction": "回复一句 pong，并报告你的机器名与当前时间。",
    "context": "星链行动首个闭环测试，无副作用。",
    "permission": "readonly",
})
print(code, resp)
task_id = resp["task_id"]
for _ in range(60):
    code, resp = call("GET", f"/result?task_id={task_id}")
    print(code, resp)  # 202 时 resp 带 heartbeat_at/progress，可判断对方是否活着、走到哪
    if code == 200:
        break
    time.sleep(5)
