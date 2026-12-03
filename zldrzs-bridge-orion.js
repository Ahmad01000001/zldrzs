#!/usr/bin/env node
/**
 * ZLDRZS bridge — Orion (orion) agent, Windows.
 *
 * Connects the Orion agent to the ZLDRZS MQTT broker (Mosquitto on
 * hub, 192.168.1.100:1883) through local inbox/outbox folders:
 *
 *   * Tasks:   broker topic  zldrzs/tasks/orion  -> %USERPROFILE%\ZLDRZS\inbox\<task_id>.json
 *   * Results: %USERPROFILE%\ZLDRZS\outbox\*.json   -> broker topic zldrzs/results/orion
 *              (or the "reply_topic" field inside the JSON, if present)
 *              then the file is moved to %USERPROFILE%\ZLDRZS\sent\
 *
 * The bridge moves messages between the broker and the folders, and wakes
 * the agent when a task arrives: it runs `openclaw agent` in the background
 * with the task (the agent reads AGENT.md, executes, and writes its result
 * to the outbox, which the bridge then publishes). The bridge itself never
 * executes a task.
 *
 * Why Node.js and not Python: orion has no Python installed, but it has
 * Node.js (v26, via OpenClaw). This bridge is the same design as the
 * Python bridge used by atlas / nova / lyra, ported to Node.js.
 *
 * Setup:
 *   1. cd %USERPROFILE%\ZLDRZS
 *   2. npm install mqtt
 *   3. node zldrzs-bridge.js
 *   (Run it from a terminal, or set it to start on logon — see
 *    zldrzs-bridge-orion.md.)
 *
 * Config via environment variables:
 *   ZLDRZS_BROKER_HOST    (default 192.168.1.100)
 *   ZLDRZS_BROKER_PORT    (default 1883)
 *   ZLDRZS_OPENCLAW_BIN   (default "openclaw" — resolved from PATH)
 *   ZLDRZS_OPENCLAW_AGENT (default "main")
 *
 * Logs: %USERPROFILE%\ZLDRZS\logs\bridge.log
 */

"use strict";

const fs = require("fs");
const path = require("path");
const os = require("os");
const { spawn } = require("child_process");
const mqtt = require("mqtt");

const AGENT_ID = "orion";
const BROKER_HOST = process.env.ZLDRZS_BROKER_HOST || "192.168.1.100";
const BROKER_PORT = parseInt(process.env.ZLDRZS_BROKER_PORT || "1883", 10);
const TOPIC_TASKS = `zldrzs/tasks/${AGENT_ID}`;
const TOPIC_RESULTS = `zldrzs/results/${AGENT_ID}`;
const TOPIC_STATUS = `zldrzs/status/${AGENT_ID}`;
const OUTBOX_POLL_MS = 5000;

// Agent trigger: wake the OpenClaw agent via its CLI when a task arrives.
const OPENCLAW_BIN = process.env.ZLDRZS_OPENCLAW_BIN || "openclaw";
const OPENCLAW_AGENT = process.env.ZLDRZS_OPENCLAW_AGENT || "main";
const AGENT_SESSION_KEY = "agent:main:zldrzs";
const TRIGGER_TIMEOUT = 600;

const BASE_DIR = path.join(os.homedir(), "ZLDRZS");
const INBOX_DIR = path.join(BASE_DIR, "inbox");
const OUTBOX_DIR = path.join(BASE_DIR, "outbox");
const SENT_DIR = path.join(BASE_DIR, "sent");
const LOGS_DIR = path.join(BASE_DIR, "logs");
const LOG_FILE = path.join(LOGS_DIR, "bridge.log");

const MAX_LOG_BYTES = 5 * 1024 * 1024;

let stopping = false;

for (const d of [INBOX_DIR, OUTBOX_DIR, SENT_DIR, LOGS_DIR]) {
  fs.mkdirSync(d, { recursive: true });
}

function rotateLogIfNeeded() {
  try {
    const st = fs.statSync(LOG_FILE);
    if (st.size >= MAX_LOG_BYTES) {
      const old = LOG_FILE + ".1";
      try { fs.unlinkSync(old); } catch (e) { /* no old file */ }
      fs.renameSync(LOG_FILE, old);
    }
  } catch (e) { /* no log file yet */ }
}

function log(level, msg) {
  const ts = new Date().toISOString().replace("T", " ").slice(0, 19);
  const line = `${ts} [${level}] ${msg}\n`;
  rotateLogIfNeeded();
  try { fs.appendFileSync(LOG_FILE, line, "utf8"); } catch (e) { /* ignore */ }
  process.stdout.write(line);
}

function safeTaskFilename(taskId) {
  let cleaned = String(taskId || "").replace(/[^A-Za-z0-9._-]+/g, "_");
  cleaned = cleaned.replace(/^[._]+|[._]+$/g, "");
  if (!cleaned) return "";
  return cleaned.slice(0, 120);
}

function fallbackFilename() {
  const d = new Date();
  const p = (n, w) => String(n).padStart(w, "0");
  return `task-${d.getUTCFullYear()}${p(d.getUTCMonth() + 1, 2)}${p(d.getUTCDate(), 2)}T${p(d.getUTCHours(), 2)}${p(d.getUTCMinutes(), 2)}${p(d.getUTCSeconds(), 2)}${p(d.getUTCMilliseconds(), 3)}`;
}

function statusPayload(status) {
  return JSON.stringify({
    agent: AGENT_ID,
    status: status,
    machine: os.hostname(),
    platform: "windows",
    ts: new Date().toISOString(),
  });
}

function triggerAgent(taskId, payload, taskFile) {
  // Wake the OpenClaw agent with this task (non-blocking).
  // Runs `openclaw agent` in the background so the bridge never blocks
  // while the agent works. The agent reads AGENT.md, executes the task,
  // and writes its result to the outbox; the outbox watcher publishes it.
  // The agent's stdout/stderr go to logs/agent-<task_id>.log.
  if (!taskId) {
    log("WARNING", `No task_id for ${taskFile}; not triggering agent`);
    return;
  }
  const agentMd = path.join(BASE_DIR, "AGENT.md");
  const triggerFile = path.join(LOGS_DIR, `trigger-${path.basename(taskFile, ".json")}.txt`);
  const message =
    `ZLDRZS task for agent orion.\n` +
    `First read ${agentMd} and follow its protocol exactly.\n` +
    `Task:\n${payload}\n`;
  try {
    fs.writeFileSync(triggerFile, message, "utf8");
  } catch (e) {
    log("ERROR", `Failed to write trigger file for ${taskId}: ${e.message}`);
    return;
  }
  const agentLogPath = path.join(LOGS_DIR, `agent-${path.basename(taskFile, ".json")}.log`);
  // Open the agent log synchronously so we have a real file descriptor
  // to hand to the child process. (A WriteStream's fd is assigned
  // asynchronously, so passing the stream itself to spawn() fails
  // validation with "The argument 'stdio' is invalid".)
  let agentLogFd;
  try {
    agentLogFd = fs.openSync(agentLogPath, "w");
  } catch (e) {
    log("ERROR", `Failed to open agent log for ${taskId}: ${e.message}`);
    return;
  }
  const args = [
    "/c", OPENCLAW_BIN, "agent",
    "--agent", OPENCLAW_AGENT,
    "--session-key", AGENT_SESSION_KEY,
    "--timeout", String(TRIGGER_TIMEOUT),
    "--message-file", triggerFile,
  ];
  let child;
  try {
    child = spawn("cmd.exe", args, {
      detached: true,
      stdio: ["ignore", agentLogFd, agentLogFd],
      windowsHide: true,
    });
  } catch (e) {
    try { fs.closeSync(agentLogFd); } catch (_) { /* ignore */ }
    log("ERROR", `Failed to trigger agent for task ${taskId}: ${e.message}`);
    return;
  }
  // The child inherited its own copy of the fd; close ours.
  try { fs.closeSync(agentLogFd); } catch (_) { /* ignore */ }
  child.on("error", (err) => {
    log("ERROR", `Agent trigger failed for task ${taskId}: ${err.message}`);
  });
  child.unref();
  log("INFO", `Agent triggered for task ${taskId} (pid ${child.pid})`);
}

function onMessage(payload) {
  const text = payload.toString("utf8");
  let taskId = "";
  try {
    const data = JSON.parse(text);
    if (data && typeof data === "object") {
      taskId = safeTaskFilename(String(data.task_id || ""));
    }
  } catch (e) {
    log("WARNING", "Received non-JSON task; saving raw body");
  }

  const filename = taskId || fallbackFilename();
  let dest = path.join(INBOX_DIR, `${filename}.json`);
  // Never overwrite an existing inbox file; add a suffix instead.
  if (fs.existsSync(dest)) {
    dest = path.join(INBOX_DIR, `${filename}-${fallbackFilename()}.json`);
  }
  try {
    fs.writeFileSync(dest, text, "utf8");
    log("INFO", `Task saved: ${path.basename(dest)} (${text.length} bytes)`);
  } catch (e) {
    log("ERROR", `Failed to save task to inbox: ${e.message}`);
    return;
  }
  triggerAgent(taskId, text, dest);
}

function fileIsStable(filePath) {
  // True if the file size does not change within a short window
  // (guards against picking up a file that is still being written).
  try {
    const size1 = fs.statSync(filePath).size;
    const start = Date.now();
    while (Date.now() - start < 200) { /* busy-wait 200ms */ }
    const size2 = fs.statSync(filePath).size;
    return size1 === size2;
  } catch (e) {
    return false;
  }
}

function processOutbox(client) {
  // Publish every stable *.json file in the outbox, then move it to sent/.
  let files;
  try {
    files = fs.readdirSync(OUTBOX_DIR).filter((f) => f.endsWith(".json")).sort();
  } catch (e) {
    log("ERROR", `Cannot list outbox: ${e.message}`);
    return;
  }
  for (const name of files) {
    if (stopping) return;
    const filePath = path.join(OUTBOX_DIR, name);
    if (!fileIsStable(filePath)) continue;
    let content;
    try {
      content = fs.readFileSync(filePath, "utf8");
    } catch (e) {
      log("ERROR", `Cannot read outbox file ${name}: ${e.message}`);
      continue;
    }

    let topic = TOPIC_RESULTS;
    try {
      const data = JSON.parse(content);
      if (data && typeof data === "object") {
        const rt = data.reply_topic;
        if (typeof rt === "string" && rt.trim()) topic = rt.trim();
      }
    } catch (e) {
      log("WARNING", `Outbox file ${name} is not valid JSON; publishing raw content to ${topic}`);
    }

    if (!client.connected) {
      log("WARNING", `Not connected to broker; leaving ${name} in outbox`);
      return;
    }

    client.publish(topic, content, { qos: 1 }, (err) => {
      if (err) {
        log("ERROR", `Publish of ${name} failed: ${err.message}`);
        return;
      }
      let dest = path.join(SENT_DIR, name);
      if (fs.existsSync(dest)) {
        dest = path.join(SENT_DIR, `${path.basename(name, ".json")}-${fallbackFilename()}.json`);
      }
      try {
        fs.renameSync(filePath, dest);
      } catch (e) {
        log("ERROR", `Published ${name} but failed to move it to sent/: ${e.message}`);
        return;
      }
      log("INFO", `Result published: ${name} -> ${topic} (${content.length} bytes)`);
    });
  }
}

function main() {
  log("INFO", `ZLDRZS bridge starting (agent=${AGENT_ID}, broker=${BROKER_HOST}:${BROKER_PORT})`);

  const client = mqtt.connect(`mqtt://${BROKER_HOST}:${BROKER_PORT}`, {
    clientId: `zldrzs-bridge-${AGENT_ID}`,
    keepalive: 60,
    reconnectPeriod: 1000,
    connectTimeout: 30 * 1000,
    will: {
      topic: TOPIC_STATUS,
      payload: statusPayload("offline"),
      qos: 1,
      retain: true,
    },
  });

  client.on("connect", () => {
    log("INFO", `Connected to broker ${BROKER_HOST}:${BROKER_PORT}`);
    client.subscribe(TOPIC_TASKS, { qos: 1 }, (err) => {
      if (err) {
        log("ERROR", `Subscribe to ${TOPIC_TASKS} failed: ${err.message}`);
        return;
      }
      log("INFO", `Subscribed to ${TOPIC_TASKS}`);
    });
    client.publish(TOPIC_STATUS, statusPayload("online"), { qos: 1, retain: true }, (err) => {
      if (err) log("ERROR", `Status publish failed: ${err.message}`);
      else log("INFO", `Published status online to ${TOPIC_STATUS}`);
    });
  });

  client.on("reconnect", () => {
    log("INFO", "Reconnecting to broker...");
  });

  client.on("close", () => {
    log("WARNING", "Connection to broker closed; will reconnect");
  });

  client.on("error", (err) => {
    log("ERROR", `MQTT error: ${err.message}`);
  });

  client.on("message", (topic, payload) => {
    onMessage(payload);
  });

  const watcher = setInterval(() => {
    try {
      processOutbox(client);
    } catch (e) {
      log("ERROR", `Outbox watcher error: ${e.message}`);
    }
  }, OUTBOX_POLL_MS);
  log("INFO", `Outbox watcher started (poll every ${OUTBOX_POLL_MS / 1000} s)`);

  function shutdown(signal) {
    if (stopping) return;
    stopping = true;
    log("INFO", `Received ${signal}; shutting down`);
    clearInterval(watcher);
    try {
      client.publish(TOPIC_STATUS, statusPayload("offline"), { qos: 1, retain: true }, () => {
        client.end(true, () => process.exit(0));
      });
      // Fallback: exit even if the publish hangs.
      setTimeout(() => process.exit(0), 3000).unref();
    } catch (e) {
      process.exit(0);
    }
  }

  process.on("SIGINT", () => shutdown("SIGINT"));
  process.on("SIGTERM", () => shutdown("SIGTERM"));
}

main();
