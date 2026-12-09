#!/bin/bash
set -u

PROJECT_DIR="/home/u390470426/availsmart"
PID_FILE="/tmp/availsmart_supervisor.pid"

if [ -f "$PID_FILE" ]; then
    OLD_PID=$(cat "$PID_FILE" 2>/dev/null || true)
    if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
        exit 0
    fi
fi

echo $$ > "$PID_FILE"
trap 'rm -f "$PID_FILE"' EXIT

# Run short bounded checks and exit cleanly before Hostinger cron's 1800s SIGKILL
for _ in 1 2 3; do
    bash "$PROJECT_DIR/watchdog.sh" >/dev/null 2>&1 || true
    sleep 12
done
