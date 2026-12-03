# Contributing to ZLDRZS

Thanks for wanting to help. ZLDRZS is mission control for a team of AI
agents — one shared chat, task routing, and full logs, all local-first.
Contributions of any size are welcome: code, docs, bug reports, ideas.

## Ground rules

- **Local-first.** Nothing in ZLDRZS sends data to the cloud. Features
  must work on a LAN / Tailscale with no internet dependency.
- **Logs above all.** Every message, task lifecycle event, agent event,
  and error must be logged. If a feature adds a new event, it must
  appear in the Logs tab.
- **No hidden execution.** Every task appears in the chat before it
  runs. Destructive tasks (delete, format, shutdown, payments,
  messaging people) always need the user's approval first.
- **Cross-platform.** Windows, Linux, and macOS. Don't assume a
  Unix-only path, shell, or line ending.
- **Keep secrets out.** Never commit tokens, passwords, API keys, or
  personal hostnames/IPs. Example configs must use placeholder values
  (e.g. `192.168.1.100`, `agent-a`).

## How to contribute

1. **Find or open an issue.** Check the Issues tab first — if one
   doesn't exist for your idea or bug, open one and describe it.
   Small, focused issues are easier to review than big ones.
2. **Fork and branch.** Fork the repo, create a branch from `main`
   (`git checkout -b fix/short-description`).
3. **Make the change.** Keep it small and focused. Add or update docs
   when behavior changes.
4. **Test it.** See "Running it locally" below. At minimum, verify
   the broker starts, the dashboard loads, and a task flows
   end-to-end.
5. **Open a pull request.** Describe what changed and why, and how
   you tested it. Link the issue it closes, if any.

## Running it locally

You need Docker (for the broker + dashboard) and Python 3.12+ or
Node.js 20+ (for the bridges, depending on the platform).

```bash
git clone https://github.com/Ahmad01000001/zldrzs.git
cd zldrzs
python3 zldrzs-setup.py   # first-run wizard: new network or join one? agent name?
docker compose up -d      # starts the broker (Mosquitto) + dashboard
```

Open `http://localhost:8080/` (or `http://<hub-machine>:8080/`).
To connect an agent, install the extension for its platform
(OpenClaw plugin, Claude MCP server, Muse skill, or the generic
bridge script) — it reads the same `zldrzs.yaml`.

A static demo of the dashboard (fake data, no server needed) lives
at `docs/demo.html` — open it in a browser.

## Project layout

| Path | What it is |
|---|---|
| `server/` | Dashboard server + `dashboard.html` (live UI, SQLite logs). |
| `mosquitto/` | Broker config (Mosquitto, used as-is). |
| `zldrzs-bridge.py` | Generic Python bridge (Linux/macOS agents). |
| `zldrzs-bridge-orion.js` | Node.js bridge (Windows agents). |
| `zldrzs-bridge-lyra.py` | Bridge variant for agents that poll their inbox. |
| `AGENT.md` | Protocol every agent follows (task → execute → result JSON). |
| `zldrzs-setup.py` | First-run wizard (writes `zldrzs.yaml`). |
| `docker-compose.yml` | One-command install (broker + dashboard). |
| `docs/` | Demo page + screenshots. |
| `PLAN.md` | Full design document (Arabic), including open questions. |
| `brand/` | Logo (PNG + SVG). |

## The protocol (short version)

Agents talk over MQTT topics:

- Tasks: `zldrzs/tasks/<agent-id>` — JSON `{task_id, from, to, title, body, reply_topic, created_at}`.
- Results: `zldrzs/results/<agent-id>` — JSON `{task_id, from, status: done|failed, result, finished_at}`.
- Status: `zldrzs/status/<agent-id>` — retained JSON `{agent, status: online|offline, machine, platform, ts}`.
- Chat: `zldrzs/chat` — `{"from": "<agent-or-user>", "text": "..."}`.
- Mentions: `@<agent-name>` in chat or in a result routes a task to
  that agent (depth limit 3, no self-mentions, no loops).

See `AGENT.md` for the full rules an agent must follow.

## Code style

- **Python** (MVP bridges/server): standard library where possible,
  `snake_case`, type hints on new public functions. Run
  `python3 -m py_compile` on changed files.
- **JavaScript** (Windows bridge): Node.js, `"use strict"`,
  `camelCase`, 2-space indent. Run `node --check` on changed files.
- **Product direction:** new work should be TypeScript / Node.js
  (see `PLAN.md` §10.5). The Python MVP is the working reference —
  port it, don't fork the design.
- Keep lines readable (< 100 chars where reasonable), and don't
  commit `__pycache__/`, `*.db`, `*.log`, or `zldrzs.yaml`
  (see `.gitignore`).

## Reporting bugs

Open an issue with:

- What you did (commands / steps).
- What you expected vs. what happened.
- The relevant log lines (`server/zldrzs.db` events, `logs/bridge.log`,
  or the dashboard Logs tab).
- Your setup: OS, Docker version, broker + dashboard versions
  (or the commit you are on).

## Good first issues

Look for issues labelled `good first issue`. Useful starting points:

- The per-agent daily token counter (publish real usage to
  `zldrzs/agents/<id>/usage` from a bridge).
- Per-platform extensions (OpenClaw npm plugin, Claude MCP server,
  Muse skill).
- Broker auth (replace `allow_anonymous` with per-agent credentials).
- Dashboard polish (mobile layout, log filters, export).

## License

MIT. By contributing, you agree your contributions are licensed
under the same MIT License (`LICENSE`).
