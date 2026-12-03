#!/usr/bin/env python3
"""
ZLDRZS bridge — Nova (nova) agent.

Connects the Nova agent to the ZLDRZS MQTT broker (Mosquitto running
on hub, 192.168.1.100:1883) through local inbox/outbox folders:

  * Tasks:   broker topic  zldrzs/tasks/nova  -> ~/ZLDRZS/inbox/<task_id>.json
  * Results: ~/ZLDRZS/outbox/*.json              -> broker topic zldrzs/results/nova
             (or the "reply_topic" field inside the JSON, if present)
             then the file is moved to ~/ZLDRZS/sent/

The bridge moves messages between the broker and the folders, and wakes
the agent when a task arrives: it runs `openclaw agent` in the background
with the task (the agent reads AGENT.md, executes, and writes its result
to the outbox, which the bridge then publishes). The bridge itself never
executes a task.

NOTE: the broker lives on hub, not on worker. If hub is
down, the bridge keeps retrying the connection automatically.

Logs: ~/ZLDRZS/logs/bridge.log
"""

import json
import logging
import logging.handlers
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import paho.mqtt.client as mqtt

AGENT_ID = "nova"
BROKER_HOST = "192.168.1.100"
BROKER_PORT = 1883
TOPIC_TASKS = f"zldrzs/tasks/{AGENT_ID}"
TOPIC_RESULTS = f"zldrzs/results/{AGENT_ID}"
TOPIC_STATUS = f"zldrzs/status/{AGENT_ID}"
OUTBOX_POLL_SECONDS = 5

# Agent trigger: wake the OpenClaw agent via its CLI when a task arrives.
OPENCLAW_BIN = (Path.home() / ".nvm" / "versions" / "node" / "v24.22.3"
                / "bin" / "openclaw")
AGENT_SESSION_KEY = "agent:main:zldrzs"
TRIGGER_TIMEOUT = 600

BASE_DIR = Path.home() / "ZLDRZS"
INBOX_DIR = BASE_DIR / "inbox"
OUTBOX_DIR = BASE_DIR / "outbox"
SENT_DIR = BASE_DIR / "sent"
LOGS_DIR = BASE_DIR / "logs"
LOG_FILE = LOGS_DIR / "bridge.log"

stop_event = threading.Event()


def setup_logging() -> logging.Logger:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("zldrzs-bridge")
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S")
    fh = logging.handlers.RotatingFileHandler(
        LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(fh)
    logger.addHandler(sh)
    return logger


log = setup_logging()


def safe_task_filename(task_id: str) -> str:
    """Sanitize a task id so it is safe to use as a file name."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", task_id or "")
    cleaned = cleaned.strip("._")
    if not cleaned:
        return ""
    # Keep the name reasonably short.
    return cleaned[:120]


def fallback_filename() -> str:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")[:-3]
    return f"task-{ts}"


def status_payload(status: str) -> str:
    """JSON status message for the dashboard (retained on zldrzs/status/<agent>)."""
    return json.dumps({
        "agent": AGENT_ID,
        "status": status,
        "machine": socket.gethostname(),
        "platform": "linux",
        "ts": datetime.now(timezone.utc).isoformat(),
    }, ensure_ascii=False)


def on_connect(client, userdata, flags, reason_code, properties=None):
    if reason_code == 0:
        log.info("Connected to broker %s:%d", BROKER_HOST, BROKER_PORT)
        client.subscribe(TOPIC_TASKS, qos=1)
        log.info("Subscribed to %s", TOPIC_TASKS)
        client.publish(TOPIC_STATUS, status_payload("online"), qos=1, retain=True)
        log.info("Published status online to %s", TOPIC_STATUS)
    else:
        log.warning("Connection refused, reason code %s", reason_code)


def on_disconnect(client, userdata, flags, reason_code, properties=None):
    if reason_code != 0:
        log.warning("Disconnected from broker (rc=%s); will reconnect",
                    reason_code)
    else:
        log.info("Disconnected from broker (clean)")


def trigger_agent(task_id: str, payload: str, task_file: Path) -> None:
    """Wake the OpenClaw agent with this task (non-blocking).

    Runs `openclaw agent` in the background so the bridge never blocks
    while the agent works. The agent reads AGENT.md, executes the task,
    and writes its result to the outbox; the outbox watcher publishes it.
    The agent's stdout/stderr go to logs/agent-<task_id>.log.
    """
    if not task_id:
        log.warning("No task_id for %s; not triggering agent",
                    task_file.name)
        return
    trigger_file = LOGS_DIR / f"trigger-{task_file.stem}.txt"
    message = (
        "ZLDRZS task for agent nova.\n"
        "First read /home/user/ZLDRZS/AGENT.md and follow its "
        "protocol exactly.\n"
        "Task:\n" + payload + "\n"
    )
    try:
        trigger_file.write_text(message, encoding="utf-8")
    except OSError as exc:
        log.error("Failed to write trigger file for %s: %s", task_id, exc)
        return
    env = dict(os.environ)
    nvm_bin = str(Path.home() / ".nvm" / "versions" / "node" / "v24.22.3"
                  / "bin")
    env["PATH"] = f"{nvm_bin}:{env.get('PATH', '')}"
    cmd = [
        str(OPENCLAW_BIN), "agent",
        "--agent", "main",
        "--session-key", AGENT_SESSION_KEY,
        "--timeout", str(TRIGGER_TIMEOUT),
        "--message-file", str(trigger_file),
    ]
    try:
        agent_log = open(LOGS_DIR / f"agent-{task_file.stem}.log",
                         "w", encoding="utf-8")
        proc = subprocess.Popen(
            cmd, env=env, stdout=agent_log,
            stderr=subprocess.STDOUT, start_new_session=True,
        )
        log.info("Agent triggered for task %s (pid %d)", task_id, proc.pid)
    except OSError as exc:
        log.error("Failed to trigger agent for task %s: %s", task_id, exc)


def on_message(client, userdata, msg):
    payload = msg.payload.decode("utf-8", errors="replace")
    task_id = ""
    try:
        data = json.loads(payload)
        if isinstance(data, dict):
            task_id = safe_task_filename(str(data.get("task_id", "") or ""))
    except (json.JSONDecodeError, ValueError):
        log.warning("Received non-JSON task on %s; saving raw body",
                    msg.topic)

    filename = task_id or fallback_filename()
    dest = INBOX_DIR / f"{filename}.json"
    # Never overwrite an existing inbox file; add a suffix instead.
    if dest.exists():
        dest = INBOX_DIR / f"{filename}-{fallback_filename()}.json"
    try:
        dest.write_text(payload, encoding="utf-8")
        log.info("Task saved: %s (%d bytes) from topic %s",
                 dest.name, len(payload), msg.topic)
    except OSError as exc:
        log.error("Failed to save task to inbox: %s", exc)
        return
    trigger_agent(task_id, payload, dest)


def file_is_stable(path: Path) -> bool:
    """True if the file size does not change within a short window
    (guards against picking up a file that is still being written)."""
    try:
        size1 = path.stat().st_size
    except OSError:
        return False
    time.sleep(0.2)
    try:
        size2 = path.stat().st_size
    except OSError:
        return False
    return size1 == size2


def process_outbox(client) -> None:
    """Publish every stable *.json file in the outbox, then move it to sent/."""
    for path in sorted(OUTBOX_DIR.glob("*.json")):
        if stop_event.is_set():
            return
        if not file_is_stable(path):
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except OSError as exc:
            log.error("Cannot read outbox file %s: %s", path.name, exc)
            continue

        topic = TOPIC_RESULTS
        try:
            data = json.loads(content)
            if isinstance(data, dict):
                rt = data.get("reply_topic")
                if isinstance(rt, str) and rt.strip():
                    topic = rt.strip()
        except (json.JSONDecodeError, ValueError):
            log.warning("Outbox file %s is not valid JSON; publishing raw "
                        "content to %s", path.name, topic)

        if not client.is_connected():
            log.warning("Not connected to broker; leaving %s in outbox",
                        path.name)
            return

        info = client.publish(topic, content, qos=1)
        try:
            info.wait_for_publish(timeout=10)
        except (ValueError, RuntimeError) as exc:
            log.error("Publish of %s failed: %s", path.name, exc)
            continue
        if not info.is_published():
            log.error("Publish of %s did not complete; leaving in outbox",
                      path.name)
            continue

        dest = SENT_DIR / path.name
        if dest.exists():
            dest = SENT_DIR / f"{path.stem}-{fallback_filename()}.json"
        try:
            shutil.move(str(path), str(dest))
        except OSError as exc:
            log.error("Published %s but failed to move it to sent/: %s",
                      path.name, exc)
            continue
        log.info("Result published: %s -> %s (%d bytes)",
                 path.name, topic, len(content))


def outbox_watcher(client) -> None:
    log.info("Outbox watcher started (poll every %d s)", OUTBOX_POLL_SECONDS)
    while not stop_event.is_set():
        try:
            process_outbox(client)
        except Exception as exc:  # keep the watcher alive no matter what
            log.exception("Outbox watcher error: %s", exc)
        stop_event.wait(OUTBOX_POLL_SECONDS)
    log.info("Outbox watcher stopped")


def handle_signal(signum, frame):
    log.info("Received signal %s; shutting down", signum)
    stop_event.set()


def main() -> int:
    for d in (INBOX_DIR, OUTBOX_DIR, SENT_DIR, LOGS_DIR):
        d.mkdir(parents=True, exist_ok=True)

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id=f"zldrzs-bridge-{AGENT_ID}")
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    client.will_set(TOPIC_STATUS, status_payload("offline"), qos=1, retain=True)

    log.info("ZLDRZS bridge starting (agent=%s, broker=%s:%d)",
             AGENT_ID, BROKER_HOST, BROKER_PORT)
    try:
        client.connect_async(BROKER_HOST, BROKER_PORT, keepalive=60)
    except Exception as exc:
        log.error("Initial connect failed: %s (will keep retrying)", exc)
    client.loop_start()

    watcher = threading.Thread(target=outbox_watcher, args=(client,),
                               name="outbox-watcher", daemon=True)
    watcher.start()

    # Main thread just waits until a shutdown signal arrives.
    while not stop_event.is_set():
        time.sleep(0.5)

    log.info("Stopping bridge...")
    watcher.join(timeout=10)
    try:
        client.publish(TOPIC_STATUS, status_payload("offline"),
                       qos=1, retain=True)
    except Exception:
        pass
    client.loop_stop()
    try:
        client.disconnect()
    except Exception:
        pass
    log.info("Bridge stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
