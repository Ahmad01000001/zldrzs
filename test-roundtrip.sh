#!/bin/bash
# ZLDRZS — Phase 1 round-trip test.
# Publishes a unique message to the broker and verifies it comes back.
# Run on hub, from the folder holding docker-compose.yml.
# Exit 0 = round-trip works. Anything else = it does not.
set -e

TOPIC="zldrzs/test"
MSG="hello-from-zldrzs-$(date +%s)"
OUT_FILE="/tmp/zldrzs-test-out.txt"

echo "== ZLDRZS round-trip test =="
echo "Topic: $TOPIC"

docker exec zldrzs-mosquitto mosquitto_sub -t "$TOPIC" -C 1 -W 15 > "$OUT_FILE" 2>/dev/null &
SUB_PID=$!
sleep 2

docker exec zldrzs-mosquitto mosquitto_pub -t "$TOPIC" -m "$MSG"
wait "$SUB_PID" || true

if grep -qx "$MSG" "$OUT_FILE" 2>/dev/null; then
  echo "ROUNDTRIP OK: received back '$MSG'"
  rm -f "$OUT_FILE"
  exit 0
else
  echo "ROUNDTRIP FAILED — received:"
  cat "$OUT_FILE" 2>/dev/null || echo "(nothing)"
  exit 1
fi
