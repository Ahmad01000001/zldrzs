#!/usr/bin/env python3
"""
ZLDRZS bridge — lyra agent.

Connects the lyra agent to the ZLDRZS MQTT broker (Mosquitto on
hub 192.168.1.100:1883) through local inbox/outbox folders:

  * Tasks:   broker topic  zldrzs/tasks/lyra  -> ~/ZLDRZS/inbox/<task_id>.json
  * Results: ~/ZLDRZS/outbox/*.json                -> broker topic zldrzs/results/lyra
             (or the "reply_topic" field inside the JSON, if present)
             then the file is moved to ~/ZLDRZS/sent/

The bridge moves messages between the broker and the folders. It does NOT
call the agent: Lyra itself checks the inbox on a schedule (a cron job)
and processes tasks, writing results to the outbox, which the bridge then
publishes. The bridge itself never executes a task.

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
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import paho.mqtt.client as mqtt

AGENT_ID = "lyra"
BROKER_HOST = "192.168.1.100"
BROKER_PORT = 1883
TOPIC_TASKS = f"zldrzs/tasks/{AGENT_ID}"
TOPIC_RESULTS = f"zldrzs/results/{AGENT_ID}"
TOPIC_STATUS = f"zldrzs/status/{AGENT_ID}"
OUTBOX_POLL_SECONDS = 5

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
    log.info("Task %s saved; Lyra cron will process it",
             task_id or dest.name)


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
