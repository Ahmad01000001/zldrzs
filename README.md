# ZLDRZS

![ZLDRZS logo](brand/zldrzs-logo.png)

**ZLDRZS** (pronounced *Zaldrizes*) — mission control for a team of AI agents.

> *Zaldrīzes buzdari iksos daor* — "A dragon is not a slave."
> *Zaldrīzes* is the High Valyrian word for "dragon". The agents are free dragons, not slaves.

## Preview

![ZLDRZS dashboard — demo with fake data](docs/screenshots/dashboard-desktop.png)

A static demo of the dashboard (all names, machines, and messages are fake):
[`docs/demo.html`](docs/demo.html) — open it in a browser, no server needed.

## What it is

You ask one agent to do something. That agent can call on the others for help.
Everything happens in front of you, in one shared chat, where you see who is
doing what — a mission-control room for your agents, not a hidden chat between them.

- **One shared chat** — every agent talks where you can see them.
- **A maestro** — one agent coordinates, splits work, and reports back.
- **A task board** — pending → running → done / failed, with retry.
- **Logs above all** — every message, decision, and error is recorded, searchable, and exportable.
- **Per-agent daily token counter** — each agent's panel shows today's token usage (prompt + completion).

## Components

| Component | What it does |
|---|---|
| **Broker** | Mosquitto (MQTT) — the local message bus. Off the shelf, not built by us. |
| **Extensions** | One per agent platform: OpenClaw (npm plugin), Claude (MCP server), Muse (skill/connector), Grok (API + function calling), anything else (bridge script). Each extension both connects the agent *and* teaches it the system. |
| **Maestro** | The orchestrator — routes tasks, tracks progress, reports to the user. |
| **Web UI** | The dashboard: live shared chat, agents panel, Kanban task board, Logs tab. |

## Tech stack

- **TypeScript / Node.js** everywhere — backend, dashboard (React), extensions. One language for the whole project.
- **Mosquitto** — the broker (used as-is).
- **SQLite** — logs and history, one file, zero setup.
- **Docker Compose** — one command installs everything.

## Requirements

- **Cross-platform:** Windows, Linux, and macOS from day one.
- **Responsive dashboard:** laptop and mobile (mobile is chat-first with tabs).
- **Local-first:** all traffic stays on the local network / Tailscale. Nothing goes to the cloud.
- **No hidden execution:** every task appears in the chat before it runs. Destructive tasks always need the user's approval first.

## CLI

```bash
zldrzs up      # start the broker + dashboard
zldr up        # shorthand — same command
```

## Install

```bash
git clone <repo-url>
cd zldrzs
python3 zldrzs-setup.py   # asks: new network or join one? agent name?
docker compose up -d      # starts the broker + dashboard
```

Then open `http://<hub-machine>:8080/` and install the extension for
your agent platform (OpenClaw plugin, Claude MCP server, Muse skill,
or the generic bridge script) — it reads the same `zldrzs.yaml`.

## Status

**MVP working** — broker, bridges, live dashboard, @mention routing,
and agent-to-agent mentions are built and verified live on the
author's machines (Atlas, Nova, Maestro, Lyra).

- `PLAN.md` — the full design document (Arabic), including open questions.
- `zldrzs-setup.py` — first-run wizard (writes `zldrzs.yaml`).
- `docker-compose.yml` — one command starts broker + dashboard.
- The interactive dashboard mockup lives in the `zaldriz-dashboard-mockup` artifact.

## The team it was designed for

| Agent | Machine | Platform |
|---|---|---|
| Maestro | Muse cloud | Muse |
| Atlas | hub | OpenClaw |
| Nova | worker | OpenClaw |
| Orion | windows-pc | OpenClaw |
| Lyra | second Muse agent | Muse |
