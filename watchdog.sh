#!/bin/bash
set -u

PROJECT_DIR="/home/u390470426/availsmart"
SOCK="$PROJECT_DIR/gunicorn.sock"
PID_FILE="$PROJECT_DIR/gunicorn.pid"
PYTHON_BIN="/opt/alt/python311/bin/python3.11"
VENV_SITE="$PROJECT_DIR/venv/lib/python3.11/site-packages"
LOG_FILE="$PROJECT_DIR/watchdog.log"
GUNICORN_LOG="$PROJECT_DIR/gunicorn_sock.log"
HEALTH_URL="http://localhost/healthz/"

# Rotate logs if > 1 MB to prevent unbounded disk growth
for lf in "$LOG_FILE" "$GUNICORN_LOG"; do
    if [ -f "$lf" ] && [ "$(wc -c < "$lf" 2>/dev/null || echo 0)" -gt 1048576 ]; then
        mv -f "$lf" "${lf}.1" 2>/dev/null || : > "$lf"
    fi
done

probe_backend() {
    curl -s -m 8 -o /dev/null -w "%{http_code}" \
        -H "Host: availsmart.in" \
        -H "X-Forwarded-Proto: https" \
        --unix-socket "$SOCK" "$HEALTH_URL" 2>/dev/null
}

is_master_alive() {
    if [ -f "$PID_FILE" ]; then
        local pid
        pid=$(cat "$PID_FILE" 2>/dev/null || true)
        if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
            return 0
        fi
    fi
    return 1
}

RESPONSE=$(probe_backend)

# If master is alive and only hit a transient slowdown, re-probe before restarting
if [ "$RESPONSE" != "200" ] && is_master_alive; then
    sleep 2
    RESPONSE=$(probe_backend)
fi

if [ "$RESPONSE" != "200" ]; then
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] Backend down (Response: $RESPONSE). Starting Gunicorn..." >> "$LOG_FILE"

    if is_master_alive; then
        OLD_PID=$(cat "$PID_FILE" 2>/dev/null || true)
        kill -TERM "$OLD_PID" 2>/dev/null || true
        sleep 2
    fi
    pkill -9 -f "gunicorn.*availsmart" 2>/dev/null || true
    rm -f "$SOCK" "$PID_FILE"

    cd "$PROJECT_DIR" || exit 1
    export PYTHONPATH="$PROJECT_DIR:$VENV_SITE"
    export DJANGO_SETTINGS_MODULE="availsmart.settings"

    # Launch detached in a new session using direct Python binary (avoids CloudLinux symlink EACCES)
    setsid -f "$PYTHON_BIN" -m gunicorn availsmart.wsgi:application \
        --bind "unix:$SOCK" \
        --pid "$PID_FILE" \
        --worker-class gthread \
        --workers 2 \
        --threads 4 \
        --timeout 60 \
        --graceful-timeout 25 \
        --keep-alive 5 \
        --max-requests 1000 \
        --max-requests-jitter 50 \
        --chdir "$PROJECT_DIR" \
        --access-logfile - \
        --error-logfile - >> "$GUNICORN_LOG" 2>&1 < /dev/null

    READY=0
    for _ in 1 2 3 4 5 6 7 8; do
        sleep 1
        if [ -S "$SOCK" ]; then
            chmod 666 "$SOCK" 2>/dev/null || true
            CHECK_CODE=$(probe_backend)
            if [ "$CHECK_CODE" = "200" ] && is_master_alive; then
                READY=1
                break
            fi
        fi
    done

    if [ "$READY" -eq 1 ]; then
        echo "[$(date '+%Y-%m-%d %H:%M:%S')] Gunicorn started and passed /healthz/ (PID: $(cat "$PID_FILE"))." >> "$LOG_FILE"
    else
        echo "[$(date '+%Y-%m-%d %H:%M:%S')] ERROR: Gunicorn failed readiness check after launch (Response: $(probe_backend))." >> "$LOG_FILE"
    fi
fi
