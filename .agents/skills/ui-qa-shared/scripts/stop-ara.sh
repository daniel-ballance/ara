#!/usr/bin/env bash
# Stop the `ara serve` started by start-ara.sh and any tmux TUI sessions for this run.
set -euo pipefail
RUN_DIR="${1:?usage: stop-ara.sh <run-dir>}"
if [ -f "$RUN_DIR/ara-serve.pid" ]; then
  PID="$(cat "$RUN_DIR/ara-serve.pid")"
  # start-ara.sh launches via setsid, so the server leads its own process group:
  # kill the whole group so uv, ara serve and hub child workers all go.
  kill -TERM -- "-$PID" 2>/dev/null || kill -TERM "$PID" 2>/dev/null || true
  rm -f "$RUN_DIR/ara-serve.pid"
fi
RUN_TAG="$(basename "$RUN_DIR")"
for s in $(tmux ls -F '#S' 2>/dev/null | grep "^qa-${RUN_TAG}" || true); do
  tmux kill-session -t "$s"
done
echo "Stopped QA run $RUN_DIR" >&2
