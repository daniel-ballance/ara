#!/usr/bin/env bash
# Stop ONLY the `ara serve` (systemd scope / process group) and tmux TUI sessions for this run.
# Never kills processes by name or pattern.
set -euo pipefail
RUN_DIR="${1:?usage: stop-ara.sh <run-dir>}"
RUN_DIR="$(cd "$RUN_DIR" && pwd)"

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

RUN_TAG="$(basename "$RUN_DIR")"
for s in $(tmux ls -F '#S' 2>/dev/null | grep "^qa-${RUN_TAG}" || true); do
  tmux kill-session -t "$s"
done
echo "Stopped QA run $RUN_DIR" >&2
