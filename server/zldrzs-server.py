#!/usr/bin/env python3
"""
ZLDRZS live dashboard server.

Serves the real ZLDRZS dashboard on a local port (like n8n) and connects
it to the live Mosquitto broker. Three jobs:

  * MQTT subscriber: subscribes to zldrzs/# on localhost:1883 and stores
    EVERY message in SQLite (events table) for the dashboard's history.
  * HTTP server (0.0.0.0:<PORT>): serves dashboard.html plus a small JSON
    API (/api/events, /api/agents, /api/stream SSE, /api/publish).
  * Logging to server.log.

Stdlib only, plus paho-mqtt. No Flask, no extra installs.
"""

import json
import logging
import logging.handlers
import os
import queue
import re
import signal
import sqlite3
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import paho.mqtt.client as mqtt

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("ZLDRZS_DB_PATH", str(BASE_DIR / "zldrzs.db")))
LOG_PATH = Path(os.environ.get("ZLDRZS_LOG_PATH", str(BASE_DIR / "server.log")))
DASHBOARD_PATH = BASE_DIR / "dashboard.html"

BROKER_HOST = os.environ.get("ZLDRZS_BROKER_HOST", "localhost")
BROKER_PORT = int(os.environ.get("ZLDRZS_BROKER_PORT", "1883"))
HTTP_PORT = int(os.environ.get("ZLDRZS_HTTP_PORT", "8080"))
HTTP_HOST = "0.0.0.0"

# Static agent info (status/current_task/last_seen/tokens are live).
AGENTS = {
    "atlas": {"id": "atlas", "name": "Atlas",
                  "machine": "hub (Ubuntu 24.04)", "platform": "OpenClaw",
                  "color": "#4a90d9"},
    "nova": {"id": "nova", "name": "Nova",
               "machine": "worker (Ubuntu 24.04)", "platform": "OpenClaw",
               "color": "#43a047"},
    "orion": {"id": "orion", "name": "Orion",
                 "machine": "orion (Windows 10 Pro)", "platform": "OpenClaw",
                 "color": "#8e44ad"},
    "lyra": {"id": "lyra", "name": "Lyra",
              "machine": "Lyra (Linux cloud)", "platform": "Muse",
              "color": "#00897b"},
    "maestro": {"id": "maestro", "name": "Maestro",
             "machine": "Maestro (Linux cloud)", "platform": "Muse",
             "color": "#e64a19"},
}

log = logging.getLogger("zldrzs-server")
log.setLevel(logging.INFO)
_fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S")
_fh = logging.handlers.RotatingFileHandler(
    LOG_PATH, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
_fh.setFormatter(_fmt)
_sh = logging.StreamHandler()
_sh.setFormatter(_fmt)
log.addHandler(_fh)
log.addHandler(_sh)

# --- SQLite (one connection, guarded by a lock) ---
db_lock = threading.Lock()
db = sqlite3.connect(str(DB_PATH), check_same_thread=False)
db.execute("PRAGMA journal_mode=WAL")
db.execute("""CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    topic TEXT NOT NULL,
    payload TEXT NOT NULL
)""")
db.execute("CREATE INDEX IF NOT EXISTS idx_events_topic_ts ON events(topic, ts)")
db.commit()

# --- Live state ---
status_lock = threading.Lock()
latest_status = {}          # agent id -> {"status": ..., "ts": ..., "machine": ...}
stream_clients = []         # list of queue.Queue, one per SSE client
stream_lock = threading.Lock()

# --- @mention routing (WhatsApp-style) ---
# Aliases a user/agent can type after @ (case-insensitive, word boundary).
MENTION_ALIASES = {
    # Keys are the internal agent ids (used in MQTT topics). Values are the
    # @mention aliases users type. NOTE: "hub" and "worker" are MACHINE
    # names, not agent names, so they are deliberately NOT aliases — mention
    # the agent by its name: @atlas (Atlas, on hub) and @nova
    # (Nova, on worker). Orion is the only agent whose name matches its
    # machine.
    "atlas": ["atlas", "stsassistant", "atlas-assistant"],
    "nova": ["nova"],
    "orion": ["orion"],
    "lyra": ["lyra"],
    "maestro": ["maestro"],
}
ALIAS_TO_AGENT = {alias: aid
                  for aid, aliases in MENTION_ALIASES.items()
                  for alias in aliases}
MENTION_DEPTH_LIMIT = 3

task_depth = {}             # task_id -> mention depth (in-memory only)
task_depth_lock = threading.Lock()
MENTION_RE = re.compile(r"@([A-Za-z0-9_-]+)")


def find_mentions(text):
    """Scan text for @aliases. Returns [(agent_id, alias)] in order of first
    appearance, deduplicated by agent id. Case-insensitive."""
    found = []
    seen = set()
    for m in MENTION_RE.finditer(text or ""):
        alias = m.group(1).lower()
        agent_id = ALIAS_TO_AGENT.get(alias)
        if agent_id and agent_id not in seen:
            seen.add(agent_id)
            found.append((agent_id, alias))
    return found


def route_mentions(from_id, text, depth, via, exclude=None):
    """Turn each @mention in text into a task on zldrzs/tasks/<agent>."""
    for agent_id, alias in find_mentions(text):
        if exclude and agent_id == exclude:
            continue
        task_id = "t-mention-%s-%s" % (
            datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S"), agent_id)
        with task_depth_lock:
            base = task_id
            n = 2
            while task_id in task_depth:
                task_id = "%s-%d" % (base, n)
                n += 1
            if len(task_depth) > 10000:
                task_depth.clear()
            task_depth[task_id] = depth
        title_text = text[:60] + ("…" if len(text) > 60 else "")
        task = {
            "task_id": task_id,
            "from": from_id,
            "to": agent_id,
            "title": "@%s mention: %s" % (alias, title_text),
            "body": text,
            "reply_topic": "zldrzs/results/%s" % agent_id,
            "created_at": now_iso(),
            "mention_depth": depth,
            "via": via,
        }
        # Fire-and-forget publish (no wait_for_publish here: this runs on
        # the paho network thread, and the loop handles QoS 1 retries).
        mqtt_client.publish("zldrzs/tasks/%s" % agent_id,
                            json.dumps(task, ensure_ascii=False), qos=1)
        log.info("Mention routed: %s -> %s (task %s, depth %d, via %s)",
                 from_id, agent_id, task_id, depth, via)


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def store_event(ts, topic, payload):
    with db_lock:
        cur = db.execute(
            "INSERT INTO events (ts, topic, payload) VALUES (?, ?, ?)",
            (ts, topic, payload))
        db.commit()
        return cur.lastrowid


def broadcast(event):
    with stream_lock:
        dead = []
        for q in stream_clients:
            try:
                q.put_nowait(event)
            except queue.Full:
                dead.append(q)
        for q in dead:
            stream_clients.remove(q)


def try_json(payload):
    try:
        data = json.loads(payload)
        return data if isinstance(data, dict) else None
    except (json.JSONDecodeError, ValueError):
        return None


def maestro_status_payload(status: str) -> str:
    """Retained status for Maestro (the maestro). This server represents
    Maestro's presence on the broker, so the dashboard shows Maestro online
    while the server is up; the will flips it offline if it dies."""
    return json.dumps({
        "agent": "maestro",
        "status": status,
        "machine": "muse (cloud)",
        "platform": "Muse",
        "ts": now_iso(),
    }, ensure_ascii=False)


def on_mqtt_connect(client, userdata, flags, reason_code, properties=None):
    if reason_code == 0:
        log.info("Connected to broker %s:%d", BROKER_HOST, BROKER_PORT)
        client.subscribe("zldrzs/#", qos=1)
        log.info("Subscribed to zldrzs/#")
        client.publish("zldrzs/status/maestro", maestro_status_payload("online"),
                       qos=1, retain=True)
        log.info("Published Maestro status online")
    else:
        log.warning("MQTT connection refused, reason code %s", reason_code)


def on_mqtt_disconnect(client, userdata, flags, reason_code, properties=None):
    if reason_code != 0:
        log.warning("Disconnected from broker (rc=%s); will reconnect",
                    reason_code)
    else:
        log.info("Disconnected from broker (clean)")


def on_mqtt_message(client, userdata, msg):
    ts = now_iso()
    payload = msg.payload.decode("utf-8", errors="replace")
    topic = msg.topic
    event_id = store_event(ts, topic, payload)
    data = try_json(payload)
    if topic.startswith("zldrzs/status/"):
        agent = topic.split("/")[-1]
        if agent in AGENTS:
            status = (data or {}).get("status", "unknown")
            with status_lock:
                latest_status[agent] = {
                    "status": status,
                    "ts": ts,
                    "machine": (data or {}).get("machine"),
                }
    # Track the mention depth of tasks we see, so a result can continue
    # the chain at depth + 1.
    m_task = re.match(r"zldrzs/tasks/([^/]+)$", topic)
    if m_task and data and data.get("task_id"):
        if isinstance(data.get("mention_depth"), int):
            with task_depth_lock:
                task_depth[data["task_id"]] = data["mention_depth"]
    broadcast({"id": event_id, "ts": ts, "topic": topic, "payload": payload})

    # --- @mention routing ---
    if topic == "zldrzs/chat":
        # Only the user's messages are routed (never agents' or maestro's):
        # the server never publishes chat itself, and this stops loops.
        if data and data.get("from") == "ahmad" and isinstance(data.get("text"), str):
            route_mentions("ahmad", data["text"], 0, "chat-mention")
    else:
        m_res = re.match(r"zldrzs/results/([^/]+)$", topic)
        if m_res and data and isinstance(data.get("result"), str):
            from_agent = m_res.group(1)
            producing_depth = 0
            if data.get("task_id"):
                with task_depth_lock:
                    producing_depth = task_depth.get(data["task_id"], 0)
            new_depth = producing_depth + 1
            if new_depth > MENTION_DEPTH_LIMIT:
                log.info("Mention depth limit reached for result %s; "
                         "not routing", data.get("task_id"))
            else:
                route_mentions(from_agent, data["result"], new_depth,
                               "agent-mention", exclude=from_agent)


def usage_tokens_today(events):
    """Sum token-usage events for today. events: list of (ts, topic, payload).
    Returns (per_agent dict, fleet_total int or None)."""
    today = datetime.now(timezone.utc).date().isoformat()
    per_agent = {}
    total = 0
    found = False
    for ts, topic, payload in events:
        m = re.match(r"zldrzs/agents/([^/]+)/usage$", topic or "")
        if not m:
            continue
        if not (ts or "").startswith(today):
            continue
        data = try_json(payload)
        if not data:
            continue
        n = None
        for key in ("total_tokens", "tokens", "total"):
            if isinstance(data.get(key), (int, float)):
                n = data[key]
                break
        if n is None:
            p = data.get("prompt_tokens")
            c = data.get("completion_tokens")
            if isinstance(p, (int, float)) and isinstance(c, (int, float)):
                n = p + c
        if n is None:
            continue
        found = True
        aid = m.group(1)
        per_agent[aid] = per_agent.get(aid, 0) + n
        total += n
    return per_agent, (total if found else None)


def compute_agents():
    """Build the /api/agents payload from the DB + live status."""
    with db_lock:
        rows = db.execute(
            "SELECT ts, topic, payload FROM events ORDER BY id DESC LIMIT 2000"
        ).fetchall()
    rows = list(reversed(rows))  # chronological
    per_agent_tokens, _ = usage_tokens_today(rows)

    tasks = {}      # task_id -> {"task": dict, "result": dict or None, "agent": id}
    last_seen = {}  # agent id -> ts
    for ts, topic, payload in rows:
        data = try_json(payload)
        m_task = re.match(r"zldrzs/tasks/([^/]+)$", topic or "")
        m_res = re.match(r"zldrzs/results/([^/]+)$", topic or "")
        if m_task and data and data.get("task_id"):
            tasks[data["task_id"]] = {"task": data, "result": None,
                                      "agent": m_task.group(1),
                                      "ts": ts}
            last_seen[m_task.group(1)] = ts
        elif m_res and data and data.get("task_id"):
            entry = tasks.get(data["task_id"])
            if entry is not None:
                entry["result"] = data
            last_seen[m_res.group(1)] = ts
        elif topic and topic.startswith("zldrzs/status/"):
            aid = topic.split("/")[-1]
            last_seen[aid] = ts
        elif data and isinstance(data.get("from"), str):
            last_seen[data["from"]] = ts

    out = []
    for aid, info in AGENTS.items():
        with status_lock:
            st = latest_status.get(aid, {})
        status = st.get("status", "unknown")
        current_task = None
        for entry in tasks.values():
            if entry["agent"] == aid and entry["result"] is None:
                current_task = entry["task"].get("title") or entry["task"].get("task_id")
        out.append({
            "id": aid,
            "name": info["name"],
            "machine": info["machine"],
            "platform": info["platform"],
            "color": info["color"],
            "status": status,
            "current_task": current_task,
            "last_seen": last_seen.get(aid),
            "tokens_today": per_agent_tokens.get(aid),
        })
    return out


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        log.info("HTTP %s - %s", self.address_string(), fmt % args)

    def _send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_text(self, body, code=200, ctype="text/plain; charset=utf-8"):
        raw = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/":
            try:
                html = DASHBOARD_PATH.read_bytes()
            except OSError as exc:
                return self._send_text("dashboard.html missing: %s" % exc, 500)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
        elif path == "/api/events":
            qs = parse_qs(parsed.query)
            try:
                limit = int(qs.get("limit", ["200"])[0])
            except ValueError:
                limit = 200
            limit = max(1, min(limit, 1000))
            with db_lock:
                rows = db.execute(
                    "SELECT id, ts, topic, payload FROM events "
                    "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            rows = list(reversed(rows))
            self._send_json([{"id": r[0], "ts": r[1], "topic": r[2],
                              "payload": r[3]} for r in rows])
        elif path == "/api/agents":
            self._send_json(compute_agents())
        elif path == "/api/stream":
            self._handle_stream()
        else:
            self._send_text("not found", 404)

    def _handle_stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        q = queue.Queue(maxsize=200)
        with stream_lock:
            stream_clients.append(q)
        try:
            self.wfile.write(b'data: {"type":"hello"}\n\n')
            self.wfile.flush()
            while True:
                try:
                    event = q.get(timeout=20)
                    line = ("data: %s\n\n" % json.dumps(event, ensure_ascii=False)).encode("utf-8")
                    self.wfile.write(line)
                    self.wfile.flush()
                except queue.Empty:
                    # heartbeat comment to keep proxies/NATs from closing
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            with stream_lock:
                if q in stream_clients:
                    stream_clients.remove(q)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path != "/api/publish":
            return self._send_text("not found", 404)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except (json.JSONDecodeError, ValueError):
            return self._send_json({"ok": False, "error": "invalid JSON"}, 400)
        topic = body.get("topic")
        payload = body.get("payload")
        if not isinstance(topic, str) or not topic:
            return self._send_json({"ok": False, "error": "missing topic"}, 400)
        # Allowed: zldrzs/chat, zldrzs/tasks/*, and ONLY zldrzs/results/maestro
        # (Maestro has no bridge, so its @mention results are published via
        # this API). Other agents' result topics stay publishable only by
        # their own bridges.
        if not (topic == "zldrzs/chat" or topic.startswith("zldrzs/tasks/")
                or topic == "zldrzs/results/maestro"):
            log.warning("Rejected publish to disallowed topic: %s", topic)
            return self._send_json({"ok": False, "error": "topic not allowed"}, 400)
        if isinstance(payload, dict):
            payload = json.dumps(payload, ensure_ascii=False)
        elif not isinstance(payload, str):
            payload = "" if payload is None else str(payload)
        info = mqtt_client.publish(topic, payload, qos=1)
        try:
            info.wait_for_publish(timeout=10)
        except (ValueError, RuntimeError) as exc:
            log.error("Publish to %s failed: %s", topic, exc)
            return self._send_json({"ok": False, "error": "publish failed"}, 500)
        if not info.is_published():
            return self._send_json({"ok": False, "error": "publish failed"}, 500)
        log.info("Published via API to %s (%d bytes)", topic, len(payload))
        self._send_json({"ok": True})


mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                          client_id="zldrzs-server")
mqtt_client.on_connect = on_mqtt_connect
mqtt_client.on_disconnect = on_mqtt_disconnect
mqtt_client.on_message = on_mqtt_message
mqtt_client.reconnect_delay_set(min_delay=1, max_delay=30)
mqtt_client.will_set("zldrzs/status/maestro", maestro_status_payload("offline"),
                     qos=1, retain=True)


def main():
    log.info("ZLDRZS server starting (http 0.0.0.0:%d, broker %s:%d)",
             HTTP_PORT, BROKER_HOST, BROKER_PORT)
    try:
        mqtt_client.connect_async(BROKER_HOST, BROKER_PORT, keepalive=60)
    except Exception as exc:
        log.error("Initial MQTT connect failed: %s (will keep retrying)", exc)
    mqtt_client.loop_start()

    server = ThreadingHTTPServer((HTTP_HOST, HTTP_PORT), Handler)
    server.daemon_threads = True
    log.info("HTTP server listening on %s:%d", HTTP_HOST, HTTP_PORT)
    log.info("Mention routing enabled (chat + agent results, depth limit %d)",
             MENTION_DEPTH_LIMIT)

    def _shutdown(signum, frame):
        log.info("Received signal %s; shutting down", signum)
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    try:
        server.serve_forever()
    finally:
        try:
            mqtt_client.publish("zldrzs/status/maestro",
                                maestro_status_payload("offline"),
                                qos=1, retain=True)
        except Exception:
            pass
        mqtt_client.loop_stop()
        try:
            mqtt_client.disconnect()
        except Exception:
            pass
        log.info("Server stopped")


if __name__ == "__main__":
    main()
