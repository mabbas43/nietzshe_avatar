#!/usr/bin/env bash
# Bring the whole stack up on this machine.
#
#   ./dev.sh              backend + frontend + Postgres
#   ./dev.sh --stop       stop everything this script started
#
# The voice interview needs no public URL: the browser holds a WebSocket to this
# backend, and the transcript is captured here as it is spoken.
#
# Payments are off in local mode: /checkout waives the fee and marks the lead
# paid, so the full-interview path is reachable without Paddle.
set -euo pipefail

cd "$(dirname "$0")"

PG_CONTAINER=digital-twin-pg
BACKEND_PORT=8000
FRONTEND_PORT=3000
RUN_DIR=.dev
LOG_DIR="$RUN_DIR/logs"

say()  { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!!\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31mERR\033[0m %s\n' "$*" >&2; exit 1; }

# --- stop ------------------------------------------------------------------

# Kill whatever is listening on a port, children included.
#
# By port rather than by recorded pid: uvicorn --reload and `npm run dev` both
# re-exec into children, and `setsid cmd &` only sometimes forks, so the pid the
# shell hands back is not reliably the one still holding the socket.
kill_port() {
    local port="$1" label="$2" pids
    # `|| true`: an empty result is a failed grep, and pipefail would take
    # that as fatal even though "nothing is listening" is the happy path.
    pids=$(ss -ltnpH "sport = :$port" 2>/dev/null \
           | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -u || true)
    [ -n "$pids" ] || return 0
    for pid in $pids; do
        say "stopping $label (pid $pid)"
        pkill -TERM -P "$pid" 2>/dev/null || true
        kill -TERM "$pid" 2>/dev/null || true
    done
    for _ in $(seq 1 20); do
        ss -ltnH "sport = :$port" 2>/dev/null | grep -q . || return 0
        sleep 0.25
    done
    for pid in $pids; do kill -KILL "$pid" 2>/dev/null || true; done
}

stop_all() {
    kill_port "$FRONTEND_PORT" frontend
    kill_port "$BACKEND_PORT" backend
    rm -f "$RUN_DIR"/*.pid
    say "Postgres left running (docker stop $PG_CONTAINER to stop it too)"
}

if [ "${1:-}" = "--stop" ]; then
    stop_all
    exit 0
fi

mkdir -p "$LOG_DIR"

for port in "$BACKEND_PORT" "$FRONTEND_PORT"; do
    if ss -ltnH "sport = :$port" 2>/dev/null | grep -q .; then
        die "port $port is already in use -- ./dev.sh --stop first"
    fi
done

# --- preflight -------------------------------------------------------------

command -v uv >/dev/null || die "uv is not installed"
command -v docker >/dev/null || die "docker is not installed"
[ -f .env ] || die ".env is missing (cp .env.example .env)"

# --- postgres --------------------------------------------------------------

if docker ps --format '{{.Names}}' | grep -qx "$PG_CONTAINER"; then
    say "Postgres already up"
elif docker ps -a --format '{{.Names}}' | grep -qx "$PG_CONTAINER"; then
    say "starting Postgres"
    docker start "$PG_CONTAINER" >/dev/null
else
    say "creating Postgres container"
    docker run -d --name "$PG_CONTAINER" \
        -e POSTGRES_PASSWORD=postgres \
        -e POSTGRES_DB=digital_twin \
        -p 5432:5432 postgres:16-alpine >/dev/null
fi

say "waiting for Postgres"
for _ in $(seq 1 30); do
    docker exec "$PG_CONTAINER" pg_isready -U postgres >/dev/null 2>&1 && break
    sleep 1
done
docker exec "$PG_CONTAINER" pg_isready -U postgres >/dev/null 2>&1 \
    || die "Postgres did not come up"

say "applying migrations"
uv run alembic upgrade head >"$LOG_DIR/alembic.log" 2>&1 \
    || { cat "$LOG_DIR/alembic.log"; die "alembic failed"; }

# --- backend ---------------------------------------------------------------

say "starting backend on :$BACKEND_PORT"
setsid --fork env PAYMENTS_ENABLED=false \
    uv run uvicorn app.main:app --reload --port "$BACKEND_PORT" \
    >"$LOG_DIR/backend.log" 2>&1

for _ in $(seq 1 40); do
    curl -sf "http://localhost:$BACKEND_PORT/health" >/dev/null 2>&1 && break
    sleep 0.5
done
curl -sf "http://localhost:$BACKEND_PORT/health" >/dev/null 2>&1 \
    || { tail -30 "$LOG_DIR/backend.log"; die "backend did not come up"; }

READY=$(curl -s "http://localhost:$BACKEND_PORT/ready" | head -c 200)
say "backend ready: $READY"

# --- frontend --------------------------------------------------------------

[ -d frontend/node_modules ] || { say "installing frontend deps"; (cd frontend && npm install); }

say "starting frontend on :$FRONTEND_PORT"
# No pid file: stop_all finds this by port, which is the only handle that
# survives `npm run dev` re-execing into next-server.
setsid --fork env -C frontend npm run dev -- --port "$FRONTEND_PORT" \
    >"$LOG_DIR/frontend.log" 2>&1

for _ in $(seq 1 60); do
    curl -sf "http://localhost:$FRONTEND_PORT" >/dev/null 2>&1 && break
    sleep 0.5
done

# --- report ----------------------------------------------------------------

echo
say "up"
echo "    app        http://localhost:$FRONTEND_PORT"
echo "    voice      http://localhost:$FRONTEND_PORT/voice"
echo "    api docs   http://localhost:$BACKEND_PORT/docs"
echo "    logs       $LOG_DIR/"
echo
echo "    talk to it at /voice, or drive the pipeline from a fixture with"
echo "    ./scripts/replay.sh"
echo "    stop with  ./dev.sh --stop"
