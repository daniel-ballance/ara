#!/usr/bin/env bash
# Unified Ara TUI QA driver across Tier B (local private tmux), Tier A2 (real Omarchy tmux
# over SSH with attached PTY / send-keys -K), and Tier A1 (Omarchy Cua Driver + Ghostty).
#
# Textual draws to stderr, so never redirect it: tracebacks and exit status show up in the pane.
#
# Usage:
#   tui.sh [--tier b|a2|a1] [--host <host>] [--omarchy-fixture] [--mode bare|tmux] [--via auto|pty|send-keys-k|pane] <cmd> ...
#
# Commands (backwards-compatible with legacy tui.sh):
#   start  <run-dir> <name> [cols] [rows]   Launch `ara tui --url` and wait until ready
#   wait   <run-dir> <name> <regex> [secs]  Block until screen matches <regex> (default 60s)
#   idle   <run-dir> <name> [secs]          Block until server /health & UI spinner are idle (default 300s)
#   keys   <run-dir> <name> <keys...>       Send keys (through attached client PTY or send-keys -K)
#   bytes  <run-dir> <name> <raw-seqs...>   Send raw terminal byte sequences to attached client PTY
#   type   <run-dir> <name> <text>          Type literal text
#   paste  <run-dir> <name> <file>          Bracketed paste of a file's contents
#   shot   <run-dir> <name> <label>         Save screen to evidence/<name>-<label>.{ansi,txt} (or .png on A1)
#   resize <run-dir> <name> <cols> <rows>   Resize terminal (TIOCSWINSZ + resize-window)
#   exit-status <run-dir> <name>            Inspect pane alive/dead state, exit code & tracebacks (JSON)
#   stop   <run-dir> <name>                 Stop ONLY this session (and private server if empty)
#   verify-root-table [--local-fixture]     Prove Omarchy's `-T root` M-Enter splits a disposable pane
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
OMARCHY_HOST_SH="$HERE/omarchy-host.sh"
OMARCHY_TMUX_PY="$HERE/omarchy-tmux.py"
OMARCHY_CUA_SH="$HERE/omarchy-cua.sh"

TIER="${ARA_QA_TUI_TIER:-}"
HOST="${ARA_QA_OMARCHY_HOST:-100.81.54.68}"
OMARCHY_FIXTURE="${ARA_QA_TMUX_FIXTURE:-0}"
A1_MODE="bare"
KEY_VIA="auto"

while [ $# -gt 0 ]; do
  case "$1" in
    --tier)
      TIER="${2:?missing value for --tier}"
      shift 2
      ;;
    --host)
      HOST="${2:?missing value for --host}"
      shift 2
      ;;
    --omarchy-fixture)
      OMARCHY_FIXTURE=1
      shift
      ;;
    --mode)
      A1_MODE="${2:?missing value for --mode}"
      shift 2
      ;;
    --via)
      KEY_VIA="${2:?missing value for --via}"
      shift 2
      ;;
    -h|--help)
      sed -n '2,23p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      break
      ;;
  esac
done

CMD="${1:?usage: tui.sh [--tier b|a2|a1] <cmd> ...}"
shift

if [ "$CMD" = "verify-root-table" ]; then
  EXTRA=()
  [ "$OMARCHY_FIXTURE" = "1" ] && EXTRA+=(--local-fixture)
  exec python3 "$OMARCHY_TMUX_PY" verify-root-table --host "$HOST" "${EXTRA[@]}" "$@"
fi

RUN_DIR="${1:?missing <run-dir>}"
NAME="${2:?missing <name>}"
shift 2

RUN_DIR="$(cd "$RUN_DIR" && pwd)"
if [ -f "$RUN_DIR/env" ]; then
  # shellcheck disable=SC1091
  source "$RUN_DIR/env"
fi

# Auto-resolve tier from persisted session metadata when not explicitly provided.
resolve_tier() {
  if [ -n "$TIER" ]; then
    echo "$TIER"
    return
  fi
  if [ -f "$RUN_DIR/tmux/$NAME.json" ]; then
    python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("tier","b"))' "$RUN_DIR/tmux/$NAME.json"
    return
  fi
  if [ -f "$RUN_DIR/omarchy-manifest.json" ]; then
    local found
    found="$(python3 - "$RUN_DIR/omarchy-manifest.json" "$NAME" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
for w in d.get("cua_windows") or []:
    if w.get("name") == sys.argv[2]:
        print("a1")
        break
PY
)"
    if [ -n "$found" ]; then
      echo "$found"
      return
    fi
  fi
  echo "b"
}

EFF_TIER="$(resolve_tier)"

case "$EFF_TIER" in
  b|a2)
    case "$CMD" in
      start)
        COLS="${1:-100}"
        ROWS="${2:-30}"
        TOKEN_ARGS=""
        [ -n "${ARA_QA_TOKEN:-}" ] && TOKEN_ARGS="--token $(printf '%q' "$ARA_QA_TOKEN")"

        if [ "$EFF_TIER" = "a2" ]; then
          REMOTE_URL="$("$OMARCHY_HOST_SH" --host "$HOST" tunnel start "$RUN_DIR")"
          REMOTE_ARA_DIR="${ARA_QA_OMARCHY_ARA_DIR:-\$HOME/Code/ara}"
          EXTRA_ENV=""
          [ -n "${ARA_QA_TUI_VISUAL:-}" ] && EXTRA_ENV="VISUAL=$(printf '%q' "$ARA_QA_TUI_VISUAL") EDITOR=$(printf '%q' "$ARA_QA_TUI_VISUAL")"
          REMOTE_CMD="TERM=xterm-256color ${EXTRA_ENV} ${REMOTE_ARA_DIR}/.venv/bin/ara tui --url '${REMOTE_URL}/ag-ui' ${TOKEN_ARGS}"
          exec python3 "$OMARCHY_TMUX_PY" start "$RUN_DIR" "$NAME" \
            --mode ssh --host "$HOST" --cols "$COLS" --rows "$ROWS" --command "$REMOTE_CMD"
        else
          MODE="local-clean"
          [ "$OMARCHY_FIXTURE" = "1" ] && MODE="local-fixture"
          EXTRA_ENV=""
          [ -n "${ARA_QA_TUI_VISUAL:-}" ] && EXTRA_ENV="VISUAL=$(printf '%q' "$ARA_QA_TUI_VISUAL") EDITOR=$(printf '%q' "$ARA_QA_TUI_VISUAL")"
          LOCAL_CMD="cd $(printf '%q' "$ARA_QA_WORKSPACE") && ARA_CONFIG_DIR=$(printf '%q' "$ARA_QA_CONFIG_DIR") TERM=xterm-256color ${EXTRA_ENV} uv run --project $(printf '%q' "$ARA_QA_REPO_ROOT") ara tui --url $(printf '%q' "${ARA_QA_URL}/ag-ui") ${TOKEN_ARGS}"
          exec python3 "$OMARCHY_TMUX_PY" start "$RUN_DIR" "$NAME" \
            --mode "$MODE" --cols "$COLS" --rows "$ROWS" --command "$LOCAL_CMD"
        fi
        ;;
      keys)
        exec python3 "$OMARCHY_TMUX_PY" keys "$RUN_DIR" "$NAME" --via "$KEY_VIA" "$@"
        ;;
      bytes)
        exec python3 "$OMARCHY_TMUX_PY" bytes "$RUN_DIR" "$NAME" "$@"
        ;;
      type)
        exec python3 "$OMARCHY_TMUX_PY" type "$RUN_DIR" "$NAME" --via "$KEY_VIA" "$1"
        ;;
      paste)
        exec python3 "$OMARCHY_TMUX_PY" paste "$RUN_DIR" "$NAME" "$1"
        ;;
      wait)
        exec python3 "$OMARCHY_TMUX_PY" wait "$RUN_DIR" "$NAME" "$@"
        ;;
      idle)
        SECS="${1:-300}"
        exec python3 "$OMARCHY_TMUX_PY" idle "$RUN_DIR" "$NAME" "$SECS" \
          --url "${ARA_QA_URL:-}" --token "${ARA_QA_TOKEN:-}"
        ;;
      shot)
        exec python3 "$OMARCHY_TMUX_PY" shot "$RUN_DIR" "$NAME" "$1"
        ;;
      resize)
        exec python3 "$OMARCHY_TMUX_PY" resize "$RUN_DIR" "$NAME" "$1" "$2"
        ;;
      exit-status)
        exec python3 "$OMARCHY_TMUX_PY" exit-status "$RUN_DIR" "$NAME"
        ;;
      stop)
        exec python3 "$OMARCHY_TMUX_PY" stop "$RUN_DIR" "$NAME"
        ;;
      *)
        echo "unknown command: $CMD" >&2
        exit 2
        ;;
    esac
    ;;

  a1)
    case "$CMD" in
      start)
        COLS="${1:-100}"
        ROWS="${2:-30}"
        REMOTE_URL="$("$OMARCHY_HOST_SH" --host "$HOST" tunnel start "$RUN_DIR")"
        exec "$OMARCHY_CUA_SH" --host "$HOST" start "$RUN_DIR" "$NAME" \
          --mode "$A1_MODE" --url "$REMOTE_URL" --cols "$COLS" --rows "$ROWS"
        ;;
      keys)
        exec "$OMARCHY_CUA_SH" --host "$HOST" keys "$RUN_DIR" "$NAME" "$@"
        ;;
      type)
        exec "$OMARCHY_CUA_SH" --host "$HOST" type "$RUN_DIR" "$NAME" "$1"
        ;;
      shot)
        exec "$OMARCHY_CUA_SH" --host "$HOST" shot "$RUN_DIR" "$NAME" "$1"
        ;;
      stop)
        exec "$OMARCHY_CUA_SH" --host "$HOST" stop "$RUN_DIR" "$NAME"
        ;;
      wait|idle|paste|resize|bytes|exit-status)
        echo "ERROR: '$CMD' on Tier A1 requires nested tmux (--mode tmux) or visual inspection via shot." >&2
        exit 2
        ;;
      *)
        echo "unknown command: $CMD" >&2
        exit 2
        ;;
    esac
    ;;

  *)
    echo "ERROR: Invalid tier '$EFF_TIER' (expected b, a2, or a1)" >&2
    exit 2
    ;;
esac
