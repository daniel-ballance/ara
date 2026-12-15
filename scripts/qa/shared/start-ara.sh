#!/usr/bin/env bash
# Start an isolated `ara serve` for UI QA against GPT-6 Luna (High).
#
# Usage: start-ara.sh <run-dir> [agent]
#   run-dir  Where this QA run keeps everything (workspace, config, logs, evidence).
#   agent    Ara agent spec under test (default: py; use `ara` for the kitchen-sink surface).
#
# Env overrides:
#   ARA_QA_MODEL   Model under test (default: chatgpt:gpt-6-luna)
#   ARA_QA_EFFORT  Reasoning effort (default: high)
#   ARA_QA_PORT    Port (default: a free port)
#   ARA_QA_TOKEN   Optional Bearer token (exercise the auth flow)
#   ARA_QA_PERMISSION_MODE  full | auto | read-only (default: auto, so approvals are exercised)
#   ARA_QA_TIMEBOX_MIN      Session timebox in minutes, enforced by qa-gate.sh (default: 60)
#   ARA_QA_TURN_BUDGET      Max Ara turns, reported by qa-gate.sh (default: 40)
#   ARA_QA_NO_WEB=1         Skip building/serving ara-web (TUI-only sessions)
#
# Idempotent: if this run dir already has a healthy server, it is reused (never start a second one).
# Uses `systemd-run --user --scope` when available so the server survives agent turn teardown,
# falling back to `setsid nohup` otherwise. Protected by an exclusive lock per run dir.
#
# Prints shell-sourceable `KEY=value` lines, and writes them to <run-dir>/env.
set -euo pipefail

RUN_DIR="${1:?usage: start-ara.sh <run-dir> [agent]}"
AGENT="${2:-py}"
MODEL="${ARA_QA_MODEL:-chatgpt:gpt-6-luna}"
EFFORT="${ARA_QA_EFFORT:-high}"
PERMISSION_MODE="${ARA_QA_PERMISSION_MODE:-auto}"
REPO_ROOT="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"

mkdir -p "$RUN_DIR"
RUN_DIR="$(cd "$RUN_DIR" && pwd)"

# Serialize concurrent starts against the same run dir so we never spawn two servers.
exec 9>"$RUN_DIR/start-ara.lock"
flock 9

server_alive() {
  if [ -f "$RUN_DIR/ara-serve.pid" ] && kill -0 "$(cat "$RUN_DIR/ara-serve.pid")" 2>/dev/null; then
    return 0
  fi
  if [ -f "$RUN_DIR/ara-serve.unit" ] && command -v systemctl >/dev/null 2>&1; then
    systemctl --user is-active --quiet "$(cat "$RUN_DIR/ara-serve.unit")" 2>/dev/null && return 0
  fi
  return 1
}

# Reuse a healthy server already running for this run dir.
if [ -f "$RUN_DIR/env" ] && server_alive; then
  # shellcheck disable=SC1091
  source "$RUN_DIR/env"
  if curl -fsS ${ARA_QA_TOKEN:+-H "Authorization: Bearer $ARA_QA_TOKEN"} "$ARA_QA_URL/health" >/dev/null 2>&1; then
    echo "Reusing healthy server for this run." >&2
    cat "$RUN_DIR/env"
    exit 0
  fi
fi
WORKSPACE="$RUN_DIR/workspace"
CONFIG_DIR="$RUN_DIR/config"
LOG="$RUN_DIR/ara-serve.log"
mkdir -p "$WORKSPACE" "$CONFIG_DIR" "$RUN_DIR/evidence"

# Disposable sandbox workspace the Ara agent works inside (never the real repo).
if [ ! -d "$WORKSPACE/.git" ]; then
  "$(dirname "$0")/seed-workspace.sh" "$WORKSPACE"
fi

# ara-web must be built for `ara serve` to serve it at `/`.
WEB_ARGS=()
if [ -n "${ARA_QA_NO_WEB:-}" ]; then
  WEB_ARGS=(--no-web)
elif [ ! -f "$REPO_ROOT/ara-web/dist/index.html" ] || [ -n "$(find "$REPO_ROOT/ara-web/src" "$REPO_ROOT/ara-ui/src" -newer "$REPO_ROOT/ara-web/dist/index.html" -print -quit 2>/dev/null)" ]; then
  echo "Building ara-web..." >&2
  (cd "$REPO_ROOT" && { [ -d node_modules/.pnpm ] || ELECTRON_SKIP_BINARY_DOWNLOAD=1 pnpm install --frozen-lockfile; } && pnpm --filter ara-web run build) >"$RUN_DIR/ara-web-build.log" 2>&1
fi

PORT="${ARA_QA_PORT:-$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')}"
URL="http://127.0.0.1:$PORT"

TOKEN_ARGS=()
if [ -n "${ARA_QA_TOKEN:-}" ]; then
  TOKEN_ARGS=(--token "$ARA_QA_TOKEN")
fi

# Isolated ARA_CONFIG_DIR keeps sessions/projects/logs out of the user's real config.
# ChatGPT auth still resolves via the OS keyring or ~/.codex/auth.json.
# Prefer a transient systemd user scope so the server is not reaped when an agent turn ends.
RUN_SLUG="$(basename "$RUN_DIR" | tr -cs 'A-Za-z0-9._-' '-' | sed 's/^-//;s/-$//' | cut -c1-48)"
UNIT_NAME=""
rm -f "$RUN_DIR/ara-serve.unit" "$RUN_DIR/ara-serve.pid"

LAUNCH_CMD='
  cd "$1"
  ARA_CONFIG_DIR="$2" setsid nohup uv run --project "$3" ara serve "${@:6}" >>"$4" 2>&1 </dev/null &
  echo $! >"$5"
'

if command -v systemd-run >/dev/null 2>&1 && systemd-run --user --scope --quiet --collect true >/dev/null 2>&1; then
  UNIT_BASE="ara-qa-serve-${RUN_SLUG:-run}-${PORT}-$$"
  UNIT_NAME="${UNIT_BASE}.scope"
  systemd-run --user --scope --quiet --collect --unit="$UNIT_BASE" \
    bash -c "$LAUNCH_CMD" _ "$WORKSPACE" "$CONFIG_DIR" "$REPO_ROOT" "$LOG" "$RUN_DIR/ara-serve.pid" \
    --agent "$AGENT" --model "$MODEL" --port "$PORT" \
    --permission-mode "$PERMISSION_MODE" "${TOKEN_ARGS[@]}" "${WEB_ARGS[@]}" 9>&-
  echo "$UNIT_NAME" >"$RUN_DIR/ara-serve.unit"
else
  bash -c "$LAUNCH_CMD" _ "$WORKSPACE" "$CONFIG_DIR" "$REPO_ROOT" "$LOG" "$RUN_DIR/ara-serve.pid" \
    --agent "$AGENT" --model "$MODEL" --port "$PORT" \
    --permission-mode "$PERMISSION_MODE" "${TOKEN_ARGS[@]}" "${WEB_ARGS[@]}" 9>&-
fi

AUTH_HEADER=()
if [ -n "${ARA_QA_TOKEN:-}" ]; then
  AUTH_HEADER=(-H "Authorization: Bearer $ARA_QA_TOKEN")
fi

for _ in $(seq 1 120); do
  if curl -fsS "${AUTH_HEADER[@]}" "$URL/health" >/dev/null 2>&1; then
    break
  fi
  if ! kill -0 "$(cat "$RUN_DIR/ara-serve.pid")" 2>/dev/null; then
    echo "ara serve exited early; see $LOG" >&2
    tail -40 "$LOG" >&2
    exit 1
  fi
  sleep 0.5
done
curl -fsS "${AUTH_HEADER[@]}" "$URL/health" >/dev/null || { echo "ara serve never became healthy; see $LOG" >&2; exit 1; }

# Reasoning effort is runtime-global; set it once the server is up.
curl -fsS "${AUTH_HEADER[@]}" -X POST "$URL/reasoning" \
  -H 'Content-Type: application/json' -d "{\"effort\":\"$EFFORT\"}" >/dev/null

NOW="$(date +%s)"
STARTED="$(grep -s '^ARA_QA_STARTED_EPOCH=' "$RUN_DIR/env" | cut -d= -f2 || true)"
STARTED="${STARTED:-$NOW}"
TIMEBOX_MIN="${ARA_QA_TIMEBOX_MIN:-60}"
# On a restart (resume), keep the original deadline and budget unless explicitly overridden.
PREV_DEADLINE="$(grep -s '^ARA_QA_DEADLINE_EPOCH=' "$RUN_DIR/env" | cut -d= -f2 || true)"
PREV_BUDGET="$(grep -s '^ARA_QA_TURN_BUDGET=' "$RUN_DIR/env" | cut -d= -f2 || true)"
if [ -n "${ARA_QA_TIMEBOX_MIN:-}" ] || [ -z "$PREV_DEADLINE" ]; then DEADLINE=$((STARTED + TIMEBOX_MIN * 60)); else DEADLINE=$PREV_DEADLINE; fi
BUDGET="${ARA_QA_TURN_BUDGET:-${PREV_BUDGET:-40}}"

cat <<EOF | tee "$RUN_DIR/env"
ARA_QA_URL=$URL
ARA_QA_PORT=$PORT
ARA_QA_RUN_DIR=$RUN_DIR
ARA_QA_WORKSPACE=$WORKSPACE
ARA_QA_CONFIG_DIR=$CONFIG_DIR
ARA_QA_LOG=$LOG
ARA_QA_PID=$(cat "$RUN_DIR/ara-serve.pid")
ARA_QA_UNIT=$UNIT_NAME
ARA_QA_MODEL=$MODEL
ARA_QA_EFFORT=$EFFORT
ARA_QA_AGENT=$AGENT
ARA_QA_REPO_ROOT=$REPO_ROOT
ARA_QA_TOKEN=${ARA_QA_TOKEN:-}
ARA_QA_STARTED_EPOCH=$STARTED
ARA_QA_DEADLINE_EPOCH=$DEADLINE
ARA_QA_TURN_BUDGET=$BUDGET
EOF
