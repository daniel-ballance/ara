#!/usr/bin/env bash
# Drive the real ara-tui binary inside tmux, against the QA server.
# Textual draws to stderr, so never redirect it: tracebacks show up in the pane after exit.
#
#   tui.sh start <run-dir> <name> [cols] [rows]   Launch `ara tui --url` in tmux and wait until the composer is ready
#   tui.sh wait  <run-dir> <name> <regex> [secs]   Block until the screen matches <regex> (default 60s); exit 1 on timeout
#   tui.sh idle  <run-dir> <name> [secs]           Block until no run is in progress (spinner/"esc stops" gone; default 300s)
#   tui.sh keys  <run-dir> <name> <tmux-keys...>   Send keys (tmux send-keys syntax: Enter, C-c, Escape, BTab, ...)
#   tui.sh type  <run-dir> <name> <text>           Type literal text (no key-name interpretation)
#   tui.sh paste <run-dir> <name> <file>           Bracketed paste of a file's contents
#   tui.sh shot  <run-dir> <name> <label>          Save the screen (with colours) to evidence/<name>-<label>.ansi + .txt
#   tui.sh resize <run-dir> <name> <cols> <rows>   Resize the terminal
#   tui.sh stop  <run-dir> <name>
set -euo pipefail
CMD="${1:?}"; RUN_DIR="${2:?}"; NAME="${3:?}"; shift 3
SESSION="qa-$(basename "$RUN_DIR")-$NAME"
# shellcheck disable=SC1091
source "$RUN_DIR/env"

case "$CMD" in
  start)
    COLS="${1:-100}"; ROWS="${2:-30}"
    TOKEN_ARGS=""
    [ -n "${ARA_QA_TOKEN:-}" ] && TOKEN_ARGS="--token $ARA_QA_TOKEN"
    tmux new-session -d -s "$SESSION" -x "$COLS" -y "$ROWS" \
      "cd '$ARA_QA_WORKSPACE' && ARA_CONFIG_DIR='$ARA_QA_CONFIG_DIR' TERM=xterm-256color uv run --project '$ARA_QA_REPO_ROOT' ara tui --url '$ARA_QA_URL/ag-ui' $TOKEN_ARGS; echo \"[ara tui exited: \$?]\"; sleep 86400"
    tmux set-option -t "$SESSION" remain-on-exit on >/dev/null
    # Never type before the TUI has drawn its composer: keystrokes sent earlier are lost.
    "$0" wait "$RUN_DIR" "$NAME" 'Ask anything' 60 >/dev/null
    ;;
  wait)
    RE="${1:?regex}"; SECS="${2:-60}"; END=$(( $(date +%s) + SECS ))
    until tmux capture-pane -t "$SESSION" -p | grep -Eq -- "$RE"; do
      if [ "$(date +%s)" -ge "$END" ]; then
        echo "timeout after ${SECS}s waiting for /$RE/; screen was:" >&2
        tmux capture-pane -t "$SESSION" -p >&2
        exit 1
      fi
      sleep 0.3
    done
    ;;
  idle)
    SECS="${1:-300}"; END=$(( $(date +%s) + SECS ))
    sleep 1
    while tmux capture-pane -t "$SESSION" -p | grep -Eq 'esc stops|working [0-9]'; do
      if [ "$(date +%s)" -ge "$END" ]; then
        echo "still running after ${SECS}s (that may itself be a stuck-run finding)" >&2
        exit 1
      fi
      sleep 0.5
    done
    ;;
  keys)   tmux send-keys -t "$SESSION" "$@" ;;
  type)   tmux send-keys -t "$SESSION" -l "$1" ;;
  paste)  tmux load-buffer -b qa "$1" && tmux paste-buffer -p -b qa -t "$SESSION" ;;
  shot)
    LABEL="${1:?label}"
    tmux capture-pane -t "$SESSION" -p -e > "$RUN_DIR/evidence/$NAME-$LABEL.ansi"
    tmux capture-pane -t "$SESSION" -p    > "$RUN_DIR/evidence/$NAME-$LABEL.txt"
    cat "$RUN_DIR/evidence/$NAME-$LABEL.txt"
    ;;
  resize) tmux resize-window -t "$SESSION" -x "$1" -y "$2" ;;
  stop)   tmux kill-session -t "$SESSION" ;;
  *) echo "unknown command $CMD" >&2; exit 2 ;;
esac
