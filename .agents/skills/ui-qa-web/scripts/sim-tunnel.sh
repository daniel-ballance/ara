#!/usr/bin/env bash
# Manage a reverse SSH tunnel so iOS Simulators on a remote Mac reach the Linux QA `ara serve`
# as `http://localhost:<port>` (a secure context, so Service Worker + Add to Home Screen work).
#
# Usage:
#   sim-tunnel.sh [--host <ssh-alias>] start  <run-dir> [port]
#   sim-tunnel.sh [--host <ssh-alias>] status <run-dir> [port]
#   sim-tunnel.sh [--host <ssh-alias>] stop   <run-dir>
#
# Env:
#   ARA_QA_SIM_HOST   SSH host alias for the macOS simulator host (default: dans-macbook-air)
#   ARA_QA_PORT       Port override if not passed as [port] or found in <run-dir>/env
#
# Idempotent and safe for concurrent runs:
#   - Serialized with flock on <run-dir>/sim-tunnel.lock.
#   - Reuses any tunnel already serving http://localhost:<port>/health on the Mac.
#   - Runs ssh inside `systemd-run --user --scope` when available so the tunnel survives agent turn
#     teardown (falling back to `setsid nohup`).
#   - `stop` terminates ONLY the tunnel scope/PID recorded for <run-dir>, never ssh by pattern.
set -euo pipefail

SIM_HOST="${ARA_QA_SIM_HOST:-dans-macbook-air}"

while [ $# -gt 0 ]; do
  case "$1" in
    --host)
      SIM_HOST="${2:?missing value for --host}"
      shift 2
      ;;
    -h|--help)
      sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      break
      ;;
  esac
done

CMD="${1:-}"
RUN_DIR="${2:-}"
PORT_ARG="${3:-}"

if [ -z "$CMD" ] || [ -z "$RUN_DIR" ]; then
  echo "usage: sim-tunnel.sh [--host <ssh-alias>] start|status|stop <run-dir> [port]" >&2
  exit 2
fi

mkdir -p "$RUN_DIR"
RUN_DIR="$(cd "$RUN_DIR" && pwd)"

SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=8)

resolve_port_and_token() {
  local env_port="" env_url="" env_token=""
  if [ -f "$RUN_DIR/env" ]; then
    env_port="$(grep -s '^ARA_QA_PORT=' "$RUN_DIR/env" | cut -d= -f2 || true)"
    env_url="$(grep -s '^ARA_QA_URL=' "$RUN_DIR/env" | cut -d= -f2 || true)"
    env_token="$(grep -s '^ARA_QA_TOKEN=' "$RUN_DIR/env" | cut -d= -f2 || true)"
  fi
  if [ -z "$env_port" ] && [ -n "$env_url" ]; then
    env_port="${env_url##*:}"
    env_port="${env_port%%/*}"
  fi
  PORT="${PORT_ARG:-${ARA_QA_PORT:-$env_port}}"
  TOKEN="${ARA_QA_TOKEN:-$env_token}"
  if [ -z "$PORT" ] || ! [[ "$PORT" =~ ^[0-9]+$ ]]; then
    echo "ERROR: Could not determine numeric QA port from args, ARA_QA_PORT, or $RUN_DIR/env." >&2
    exit 1
  fi
}

check_local_health() {
  local hdr=()
  [ -n "$TOKEN" ] && hdr=(-H "Authorization: Bearer $TOKEN")
  curl -fsS -m 3 "${hdr[@]}" "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1
}

check_mac_health() {
  if [ -n "$TOKEN" ]; then
    printf 'header = "Authorization: Bearer %s"\n' "$TOKEN" | \
      ssh "${SSH_OPTS[@]}" "$SIM_HOST" "curl -fsS -m 4 -K - http://localhost:${PORT}/health >/dev/null" 2>/dev/null
  else
    ssh "${SSH_OPTS[@]}" "$SIM_HOST" "curl -fsS -m 4 http://localhost:${PORT}/health >/dev/null" 2>/dev/null
  fi
}

case "$CMD" in
  status)
    resolve_port_and_token
    if check_mac_health; then
      echo "http://localhost:${PORT}"
      exit 0
    fi
    exit 1
    ;;

  stop)
    if [ -f "$RUN_DIR/sim-tunnel.unit" ]; then
      UNIT="$(cat "$RUN_DIR/sim-tunnel.unit")"
      if [ -n "$UNIT" ] && command -v systemctl >/dev/null 2>&1; then
        systemctl --user stop "$UNIT" 2>/dev/null || true
      fi
      rm -f "$RUN_DIR/sim-tunnel.unit"
    fi
    if [ -f "$RUN_DIR/sim-tunnel.pid" ]; then
      PID="$(cat "$RUN_DIR/sim-tunnel.pid")"
      if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
        kill -TERM -- "-$PID" 2>/dev/null || kill -TERM "$PID" 2>/dev/null || true
        for _ in $(seq 1 20); do
          kill -0 "$PID" 2>/dev/null || break
          sleep 0.1
        done
      fi
      rm -f "$RUN_DIR/sim-tunnel.pid"
    fi
    echo "Stopped simulator tunnel for $RUN_DIR" >&2
    ;;

  start)
    resolve_port_and_token
    if ! check_local_health; then
      echo "ERROR: Local ara serve is not healthy at http://127.0.0.1:${PORT}/health. Start it first with start-ara.sh." >&2
      exit 1
    fi

    exec 9>"$RUN_DIR/sim-tunnel.lock"
    flock 9

    if check_mac_health; then
      echo "Reusing active reverse tunnel on ${SIM_HOST} -> http://localhost:${PORT}" >&2
      echo "http://localhost:${PORT}"
      exit 0
    fi

    # Clean up any dead unit/pid metadata from a previously exited tunnel for this run only.
    rm -f "$RUN_DIR/sim-tunnel.unit" "$RUN_DIR/sim-tunnel.pid"
    LOG="$RUN_DIR/sim-tunnel.log"
    RUN_SLUG="$(basename "$RUN_DIR" | tr -cs 'A-Za-z0-9._-' '-' | sed 's/^-//;s/-$//' | cut -c1-40)"

    LAUNCH_CMD='
      setsid nohup ssh -o BatchMode=yes -o ConnectTimeout=8 -o ExitOnForwardFailure=yes \
        -o ServerAliveInterval=30 -o ServerAliveCountMax=3 \
        -N -R "$1:127.0.0.1:$1" "$2" >>"$3" 2>&1 </dev/null &
      echo $! >"$4"
    '

    if command -v systemd-run >/dev/null 2>&1 && systemd-run --user --scope --quiet --collect true >/dev/null 2>&1; then
      UNIT_BASE="ara-qa-tunnel-${RUN_SLUG:-run}-${PORT}-$$"
      systemd-run --user --scope --quiet --collect --unit="$UNIT_BASE" \
        bash -c "$LAUNCH_CMD" _ "$PORT" "$SIM_HOST" "$LOG" "$RUN_DIR/sim-tunnel.pid" 9>&-
      echo "${UNIT_BASE}.scope" >"$RUN_DIR/sim-tunnel.unit"
    else
      bash -c "$LAUNCH_CMD" _ "$PORT" "$SIM_HOST" "$LOG" "$RUN_DIR/sim-tunnel.pid" 9>&-
    fi

    PID="$(cat "$RUN_DIR/sim-tunnel.pid")"
    for _ in $(seq 1 30); do
      if check_mac_health; then
        echo "http://localhost:${PORT}"
        exit 0
      fi
      if ! kill -0 "$PID" 2>/dev/null; then
        echo "ERROR: Reverse SSH tunnel exited early; see $LOG" >&2
        tail -20 "$LOG" >&2 || true
        exit 1
      fi
      sleep 0.5
    done

    echo "ERROR: Reverse SSH tunnel did not verify from ${SIM_HOST} at http://localhost:${PORT}/health; see $LOG" >&2
    tail -20 "$LOG" >&2 || true
    exit 1
    ;;

  *)
    echo "usage: sim-tunnel.sh [--host <ssh-alias>] start|status|stop <run-dir> [port]" >&2
    exit 2
    ;;
esac
