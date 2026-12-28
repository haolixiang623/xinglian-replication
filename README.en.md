<div align="center">

# ✨ Xinglian （星链）

**Make a fleet of AI agents — across vendors and machines — work like an organized team.**

The decision-maker only gives orders and approves · a coordinator splits tasks and verifies delivery · a station queues and logs · executors claim and report back

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11+-blue.svg)](https://www.python.org/)
[![Agents](https://img.shields.io/badge/Agents-Codex%20%7C%20Claude%20Code%20%7C%20Gemini%20%7C%20Grok-8A2BE2.svg)](#supported-executors)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)

[简体中文](README.md) · **English**

![Xinglian star-map dashboard](assets/board-preview.png)

*Star-map dashboard: each planet is an executor — glowing means busy, the health dot shows channel success rate, the satellite marks the quota source.*

</div>

---

## What is this?

You have a pile of coding agents — Codex, Claude Code, Gemini, Grok — scattered across different machines and accounts. Xinglian is the **dispatch and governance layer** above them:

- You **never relay messages between agents** — give one order, and work is distributed, parallelized, reassigned, and verified automatically;
- Every agent holds a **formal post and permission tier** (read-only / write / merge), and everything it does is logged and auditable;
- Channels die, quotas run out, tasks hang silently — **mechanisms handle it automatically**, no human babysitting.

> In one line: **agents do the work; Xinglian makes them a team.**

## Architecture

```mermaid
flowchart TD
    A["👑 Decision-maker<br/>orders · approvals"] --> B["🧭 Coordinator (Muse)<br/>splits tasks · sets acceptance · summarizes"]
    B --> C["🛰️ Station<br/>queue · anti-double-claim · audit log"]
    C --> D["💻 Machine A executors<br/>Chief / Counsel / Support"]
    C --> E["☁️ Machine B executors<br/>Batch / Review / Backup"]
    D --> F["✅ Acceptance evidence<br/>remote merge / landed doc / smoke test"]
    E --> F
    F --> B
```

Four layers, capped: decision → coordination → station → execution. No nesting below the execution layer.

## Core features

| Feature | What it does |
|---|---|
| 🎯 **Dispatch-based collaboration** | One slice, one PR; parallelize whenever possible. Task cards require an estimate and an evidence type |
| 🛡️ **Full autonomy + post-hoc audit** | Agents may write and merge without per-step approval; checks must be green before merge, and spending / external contact / contracts still need a human |
| 🔍 **Acceptance trusts the remote** | No verbal "done": merge tasks must be verified in `main`; missing evidence is flagged as suspect |
| 💓 **Self-healing for silent hangs** | Heartbeat stopped >5 min, timeout with no output, or unclaimed pending → automatic reassignment; still producing output or editing files → let it finish |
| 📊 **Channel health ledger** | Every task records claim latency, duration, and failure class; success rates light up the star map so flaky channels are obvious |
| 🪑 **Vacancy mechanism** | A dead channel is auto-blocked from dispatch and its in-flight tasks reassigned; replacements are only proposed — the decision-maker approves; recovery is one-click |
| 🎚️ **Task tiers L0–L3** | Batch work goes to free pools, hard problems to strong models, adjudication only to review seats — save quota without losing quality |
| 🔎 **Rotating inspection** | Heterogeneous cross-review (never self-review); daily anomaly sweep with follow-up reviews |
| 🌌 **Star-map dashboard** | Floating-planet visualization: status, health, quota source, pending queue — readable on a phone |

## How is this different?

- **Not another agent framework**: vendor- and model-agnostic — Codex / Claude Code / Gemini / Grok / WorkBuddy serve in one mixed team;
- **Not a chat room**: dispatch-based collaboration, not free-form chat — every task has acceptance criteria and evidence requirements;
- **Governance first**: permission tiers, audit trails, promotion metrics (adoption / success / rework rates), vacancy handling — it manages *a team*, not *a session*;
- **Distilled from real operations**: every mechanism comes from a real incident review (silent hangs, memory blow-ups, mass channel revocation) — see `docs/`.

## Quick start

```bash
# 1. Start the station (Python standard library only, loopback-bound, shared-key auth, fail-closed)
export XINGLIAN_KEY="<random string, 16+ chars>"
export XINGLIAN_MAX_PERMISSION="merge"
python3 station/agent.py --host 127.0.0.1 --port 18765

# 2. Configure the registry (copy the template, fill in your machines and executors)
cp config/registry.example.json config/registry.json

# 3. Start an executor wrapper on each machine (Gemini agy shown here)
python3 wrappers/gemini/gemini_agent.py

# 4. Dispatch your first task (tier and evidence type are required)
python3 tools/xinglian_dispatch.py <agent-id> "Fix the login page flicker" merge L1 code-merged
```

For a full from-scratch setup see the deployment docs in [`docs/`](docs/) and [`SECRETS.md`](SECRETS.md); to rebuild the star map see [`board-frontend/README.md`](board-frontend/README.md).

## Supported executors

| Client | Typical post | Notes |
|---|---|---|
| Codex | Chief / Counsel | Official subscription; strong reasoning and coding lead |
| Gemini (agy) | Counsel / Chief / Deputy Chief | Pro subscription quota; review and construction |
| Claude Code | Reviewer / Emergency | Can front multiple models via a gateway |
| Grok Build | Deputy / Mobile | Premium accounts for parallel cover |
| WorkBuddy | Support | Isolated gateway; batch and supplementary channel |

Adding an agent = writing one wrapper (poll the station → claim → invoke the client → report back with the three-line decision disclosure). Templates live in `wrappers/`.

## Layout

```
station/         Station runtime (zero dependencies, loopback only, shared-key auth)
wrappers/        Executor wrapper sources
board/           Star-map dashboard snapshot fetcher
board-frontend/  Star-map data contract and reference frontend
inspection/      Rotating inspection sweep and review dispatch
promotion/       Promotion metrics scripts
health/          Channel health ledger, long-task watch, vacancy check
tools/           Dispatch tool, task cleanup, resident tunnel
config/          Sanitized registry / agents templates and env examples
docs/            Protocol, deployment, org design, incident reviews
assets/          README images
```

## Ground rules (for replicators)

- **Secrets never enter the repo**: keys, tokens, private keys, and auth codes are never committed; config comes from environment variables or local files, and a full scan must come back clean before every push.
- Personal domains, accounts, and machine identifiers use placeholders (`example.com` / `host-a` / `host-b` / `OWNER`), replaced locally at deploy time.
- Runtime data stays out: tasks, snapshots, ledgers, and audit logs live only locally.
- Checks green before merge; spending, external contact, and contracts require the decision-maker's confirmation.

## Contributing

PRs welcome: new wrappers, mechanism improvements, docs, and incident reviews. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT + NO CLAUDE (MITNC-1.0)](LICENSE): MIT-style freedoms for everyone, except Anthropic and its crawlers, Claude Code, and other Excluded Parties, who receive no rights to access, crawl, train on, or otherwise use this work. Independent third parties using their own chosen tools for their own non-Anthropic purposes are not restricted. This is not an OSI-approved open source license; GitHub displays it as "Other".
