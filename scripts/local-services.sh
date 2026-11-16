#!/bin/bash
# ============================================================================
# AutoConcierge — local service control (no Docker)
# ============================================================================
# Starts the four services that mirror the docker-compose stack against the
# already-running local PostgreSQL and Redis instances:
#
#   backend        Flask API on :5000            (backend/run_dev.py)
#   celery-worker  Celery worker, all 6 queues   (app.celery.celery worker)
#   celery-beat    Celery beat scheduler         (app.celery.celery beat)
#   frontend       Vite dev server on :5173      (npm run dev)
#
# The Vite dev server proxies /api to http://localhost:5000 (see vite.config.ts),
# so the frontend only ever talks to the backend on :5000.
#
# Usage:
#   scripts/local-services.sh start     # start everything (idempotent)
#   scripts/local-services.sh stop      # stop everything
#   scripts/local-services.sh restart   # stop then start
#   scripts/local-services.sh status    # show PID/port/health per service
#   scripts/local-services.sh logs      # tail all service logs
# ============================================================================
set -uo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="$ROOT_DIR/backend"
LOG_DIR="$ROOT_DIR/logs"
VENV="$BACKEND_DIR/venv"
DOTENV="$VENV/bin/dotenv"

BACKEND_PORT="${BACKEND_PORT:-5000}"
FRONTEND_PORT="${FRONTEND_PORT:-5173}"
CELERY_CONCURRENCY="${CELERY_CONCURRENCY:-4}"
CELERY_QUEUES="default,emails,ai,payments,pdf,notifications"

SERVICES=(backend celery-worker celery-beat frontend)

mkdir -p "$LOG_DIR"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

pidfile() { echo "$LOG_DIR/$1.pid"; }

# A distinctive substring of the service's command line. Used to confirm that
# a PID recorded in a pidfile is still *our* process and not an unrelated one
# that happened to recycle the same PID after the original exited.
service_marker() {
    case "$1" in
        backend)       echo "run_dev.py" ;;
        celery-worker) echo "app.celery.celery worker" ;;
        celery-beat)   echo "app.celery.celery beat" ;;
        frontend)      echo "npm run dev" ;;
        *)             echo "" ;;
    esac
}

# Is the service recorded in logs/<name>.pid still alive?
is_running() {
    local file pid marker cmdline
    file="$(pidfile "$1")"
    [[ -f "$file" ]] || return 1
    pid="$(cat "$file" 2>/dev/null)"
    [[ -n "$pid" ]] || return 1
    kill -0 "$pid" 2>/dev/null || return 1

    # Guard against PID reuse: the recorded PID must still be running the
    # command line we expect for this service.
    marker="$(service_marker "$1")"
    [[ -n "$marker" ]] || return 0
    cmdline="$(tr '\0' ' ' <"/proc/$pid/cmdline" 2>/dev/null)"
    [[ "$cmdline" == *"$marker"* ]]
}

# Wait until an HTTP endpoint answers 200, up to $2 seconds.
# $3 is the per-request timeout (the Vite dev server can be slow on its
# first request while it optimizes dependencies, so it gets a longer one).
wait_for_http() {
    local url="$1" timeout="${2:-30}" req_timeout="${3:-2}" waited=0
    while ((waited < timeout)); do
        # stderr is dropped: a connection refusal is expected while the
        # service is still booting and is not an error worth printing.
        if curl -fs -o /dev/null --max-time "$req_timeout" "$url" 2>/dev/null; then
            return 0
        fi
        sleep 1
        waited=$((waited + 1))
    done
    return 1
}


# ---------------------------------------------------------------------------
# Start
# ---------------------------------------------------------------------------

start_backend() {
    if is_running backend; then
        printf '  %-14s already running (pid %s)\n' backend "$(cat "$(pidfile backend)")"
        return 0
    fi
    mkdir -p "$BACKEND_DIR/uploads" "$BACKEND_DIR/uploads/employee_documents"
    : >"$LOG_DIR/backend.log"
    (
        cd "$BACKEND_DIR" || exit 1
        PORT="$BACKEND_PORT" HOST=0.0.0.0 exec setsid "$DOTENV" -f "$BACKEND_DIR/.env" run -- \
            "$VENV/bin/python" run_dev.py
    ) >>"$LOG_DIR/backend.log" 2>&1 &
    echo $! >"$(pidfile backend)"
    printf '  %-14s started (pid %s)\n' backend "$!"
}

start_celery_worker() {
    if is_running celery-worker; then
        printf '  %-14s already running (pid %s)\n' celery-worker "$(cat "$(pidfile celery-worker)")"
        return 0
    fi
    : >"$LOG_DIR/celery-worker.log"
    (
        cd "$BACKEND_DIR" || exit 1
        exec setsid "$DOTENV" -f "$BACKEND_DIR/.env" run -- \
            "$VENV/bin/celery" -A app.celery.celery worker \
            --loglevel=info --concurrency="$CELERY_CONCURRENCY" -Q "$CELERY_QUEUES"
    ) >>"$LOG_DIR/celery-worker.log" 2>&1 &
    echo $! >"$(pidfile celery-worker)"
    printf '  %-14s started (pid %s)\n' celery-worker "$!"
}

start_celery_beat() {
    if is_running celery-beat; then
        printf '  %-14s already running (pid %s)\n' celery-beat "$(cat "$(pidfile celery-beat)")"
        return 0
    fi
    : >"$LOG_DIR/celery-beat.log"
    (
        cd "$BACKEND_DIR" || exit 1
        exec setsid "$DOTENV" -f "$BACKEND_DIR/.env" run -- \
            "$VENV/bin/celery" -A app.celery.celery beat \
            --loglevel=info --scheduler celery.beat.PersistentScheduler
    ) >>"$LOG_DIR/celery-beat.log" 2>&1 &
    echo $! >"$(pidfile celery-beat)"
    printf '  %-14s started (pid %s)\n' celery-beat "$!"
}

start_frontend() {
    if is_running frontend; then
        printf '  %-14s already running (pid %s)\n' frontend "$(cat "$(pidfile frontend)")"
        return 0
    fi
    : >"$LOG_DIR/frontend.log"
    (
        cd "$ROOT_DIR" || exit 1
        exec setsid npm run dev
    ) >>"$LOG_DIR/frontend.log" 2>&1 &
    echo $! >"$(pidfile frontend)"
    printf '  %-14s started (pid %s)\n' frontend "$!"
}


start_all() {
    echo "Starting AutoConcierge services..."
    start_backend
    start_celery_worker
    start_celery_beat
    start_frontend

    echo
    echo "Waiting for services to become ready..."
    if wait_for_http "http://127.0.0.1:$BACKEND_PORT/api/health" 45; then
        printf '  %-14s healthy  (http://127.0.0.1:%s/api/health)\n' backend "$BACKEND_PORT"
    else
        printf '  %-14s NOT ready - see %s\n' backend "$LOG_DIR/backend.log"
    fi
    if wait_for_http "http://127.0.0.1:$FRONTEND_PORT/" 60 10; then
        printf '  %-14s ready    (http://127.0.0.1:%s/)\n' frontend "$FRONTEND_PORT"
    else
        printf '  %-14s NOT ready - see %s\n' frontend "$LOG_DIR/frontend.log"
    fi
    echo
    echo "Logs: $LOG_DIR"
}

# ---------------------------------------------------------------------------
# Stop
# ---------------------------------------------------------------------------

stop_service() {
    local name="$1"
    local file pid waited
    file="$(pidfile "$name")"

    if ! is_running "$name"; then
        rm -f "$file"
        printf '  %-14s not running\n' "$name"
        return 0
    fi

    pid="$(cat "$file")"
    # The process was started with setsid, so its PGID equals its PID and the
    # whole group (npm -> vite, celery -> prefork children) can be signalled.
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null

    waited=0
    while kill -0 "$pid" 2>/dev/null && ((waited < 10)); do
        sleep 1
        waited=$((waited + 1))
    done
    if kill -0 "$pid" 2>/dev/null; then
        kill -KILL -- "-$pid" 2>/dev/null || kill -KILL "$pid" 2>/dev/null
    fi

    rm -f "$file"
    printf '  %-14s stopped\n' "$name"
}

stop_all() {
    echo "Stopping AutoConcierge services..."
    for name in "${SERVICES[@]}"; do
        stop_service "$name"
    done
}


# ---------------------------------------------------------------------------
# Status / logs
# ---------------------------------------------------------------------------

status_all() {
    local name pid state detail
    printf '%-15s %-9s %-8s %s\n' SERVICE STATE PID DETAIL
    for name in "${SERVICES[@]}"; do
        if is_running "$name"; then
            pid="$(cat "$(pidfile "$name")")"
            state="running"
        else
            pid="-"
            state="stopped"
        fi

        case "$name" in
            backend)
                detail="http://127.0.0.1:$BACKEND_PORT/api/health"
                if [[ "$state" == "running" ]] && ! curl -fs -o /dev/null --max-time 2 \
                        "http://127.0.0.1:$BACKEND_PORT/api/health" 2>/dev/null; then
                    detail="$detail (no response)"
                fi
                ;;
            frontend)
                detail="http://127.0.0.1:$FRONTEND_PORT/"
                ;;
            celery-worker)
                detail="queues: $CELERY_QUEUES"
                ;;
            celery-beat)
                detail="schedule: every 5 min + daily cleanup"
                ;;
        esac
        printf '%-15s %-9s %-8s %s\n' "$name" "$state" "$pid" "$detail"
    done

    echo
    echo "Listening ports:"
    ss -lptnH "sport = :$BACKEND_PORT or sport = :$FRONTEND_PORT" 2>/dev/null | \
        awk '{print "  " $4 "  " $6}'
}

logs_all() {
    tail -n 40 -F \
        "$LOG_DIR/backend.log" \
        "$LOG_DIR/celery-worker.log" \
        "$LOG_DIR/celery-beat.log" \
        "$LOG_DIR/frontend.log"
}

# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

case "${1:-start}" in
    start)   start_all ;;
    stop)    stop_all ;;
    restart) stop_all; echo; start_all ;;
    status)  status_all ;;
    logs)    logs_all ;;
    *)
        echo "Usage: $0 {start|stop|restart|status|logs}" >&2
        exit 2
        ;;
esac
