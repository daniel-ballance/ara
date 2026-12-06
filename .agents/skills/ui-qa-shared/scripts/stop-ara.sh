#!/usr/bin/env bash
# Stop ONLY the `ara serve` (systemd scope / process group), run-owned Omarchy/tmux resources
# recorded in <run-dir>/omarchy-manifest.json, and legacy run-scoped tmux sessions for this run.
# Never kills processes by name or pattern, and never touches the user's default tmux server
# except for legacy `qa-<run-tag>*` sessions if any exist.
set -euo pipefail
RUN_DIR="${1:?usage: stop-ara.sh <run-dir>}"
RUN_DIR="$(cd "$RUN_DIR" && pwd)"
HERE="$(cd "$(dirname "$0")" && pwd)"
OMARCHY_HOST_SH="$HERE/../../ui-qa-tui/scripts/omarchy-host.sh"

# 1. Tear down any run-owned Omarchy/tmux/Cua resources recorded in omarchy-manifest.json.
if [ -f "$RUN_DIR/omarchy-manifest.json" ] && [ -x "$OMARCHY_HOST_SH" ]; then
  "$OMARCHY_HOST_SH" cleanup "$RUN_DIR" || true
elif [ -f "$RUN_DIR/omarchy-manifest.json" ] && [ -f "$OMARCHY_HOST_SH" ]; then
  bash "$OMARCHY_HOST_SH" cleanup "$RUN_DIR" || true
fi

# 2. Stop the run's ara serve systemd scope / process group.
if [ -f "$RUN_DIR/ara-serve.unit" ]; then
  UNIT="$(cat "$RUN_DIR/ara-serve.unit")"
  if [ -n "$UNIT" ] && command -v systemctl >/dev/null 2>&1; then
    systemctl --user stop "$UNIT" 2>/dev/null || true
  fi
  rm -f "$RUN_DIR/ara-serve.unit"
fi

if [ -f "$RUN_DIR/ara-serve.pid" ]; then
  PID="$(cat "$RUN_DIR/ara-serve.pid")"
  if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
    # start-ara.sh launches via setsid, so the server leads its own process group:
    # kill only that process group so uv, ara serve and hub child workers all go.
    kill -TERM -- "-$PID" 2>/dev/null || kill -TERM "$PID" 2>/dev/null || true
    for _ in $(seq 1 30); do
      kill -0 "$PID" 2>/dev/null || break
      sleep 0.1
    done
  fi
  rm -f "$RUN_DIR/ara-serve.pid"
fi

# 3. Backwards compatibility: clean up any legacy default-server tmux sessions for this run only.
RUN_TAG="$(basename "$RUN_DIR")"
for s in $(tmux ls -F '#S' 2>/dev/null | grep "^qa-${RUN_TAG}" || true); do
  tmux kill-session -t "$s" 2>/dev/null || true
done
echo "Stopped QA run $RUN_DIR" >&2
