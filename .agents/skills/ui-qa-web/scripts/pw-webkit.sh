#!/usr/bin/env bash
# Real WebKit (Safari's engine) for hosts that can't run Playwright's WebKit natively (e.g. Fedora).
# Runs the official Playwright image as a browser server on the host network; web.mjs connects to it.
#
#   pw-webkit.sh start    Start (or reuse) the server; prints its ws:// endpoint
#   pw-webkit.sh status   Print the endpoint if it is up, else exit 1
#   pw-webkit.sh stop
#
# The image version always matches the locally installed `playwright` package (they must match).
# Env: ARA_QA_PW_PORT (default 39555), ARA_QA_CONTAINER (podman|docker, default: whichever exists).
set -euo pipefail
CMD="${1:-start}"
PORT="${ARA_QA_PW_PORT:-39555}"
NAME="ara-qa-pw-webkit"
ENGINE="${ARA_QA_CONTAINER:-$(command -v podman >/dev/null && echo podman || echo docker)}"
WS="ws://127.0.0.1:$PORT/"
HERE="$(cd "$(dirname "$0")" && pwd)"

up() { curl -s -o /dev/null --max-time 2 "http://127.0.0.1:$PORT/"; }

case "$CMD" in
  status) up && echo "$WS" || exit 1 ;;
  stop) "$ENGINE" rm -f "$NAME" >/dev/null 2>&1 || true ;;
  start)
    if up; then echo "$WS"; exit 0; fi
    PW_DIR="$("$HERE/setup-playwright.sh")"
    VER="$(node -p "require('$PW_DIR/node_modules/playwright/package.json').version")"
    IMAGE="mcr.microsoft.com/playwright:v$VER-noble"
    "$ENGINE" image inspect "$IMAGE" >/dev/null 2>&1 || "$ENGINE" pull -q "$IMAGE" >/dev/null
    "$ENGINE" rm -f "$NAME" >/dev/null 2>&1 || true
    "$ENGINE" run -d --rm --name "$NAME" --network host --init --ipc host "$IMAGE" \
      /bin/sh -c "npx -y playwright@$VER run-server --port $PORT --host 127.0.0.1" >/dev/null
    for _ in $(seq 1 120); do up && { echo "$WS"; exit 0; }; sleep 0.5; done
    echo "WebKit server did not come up; logs:" >&2; "$ENGINE" logs "$NAME" >&2 || true; exit 1
    ;;
  *) echo "usage: pw-webkit.sh start|status|stop" >&2; exit 2 ;;
esac
