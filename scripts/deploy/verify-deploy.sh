#!/usr/bin/env bash
# Trigger (optional) and verify that local ara-web.service serves the expected origin/main SHA.
#
# Usage:
#   scripts/deploy/verify-deploy.sh [--url http://127.0.0.1:8000] [--expected-sha SHA] [--no-trigger]
set -euo pipefail

URL="${ARA_DEPLOY_URL:-http://127.0.0.1:8000}"
EXPECTED_SHA=""
TRIGGER=1
TIMEOUT_S="${ARA_DEPLOY_VERIFY_TIMEOUT:-90}"

while [ $# -gt 0 ]; do
  case "$1" in
    --url) URL="${2:?missing value for --url}"; shift 2 ;;
    --expected-sha) EXPECTED_SHA="${2:?missing value for --expected-sha}"; shift 2 ;;
    --no-trigger) TRIGGER=0; shift ;;
    --timeout) TIMEOUT_S="${2:?missing value for --timeout}"; shift 2 ;;
    -h|--help)
      sed -n '2,6p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *) echo "Unknown flag: $1" >&2; exit 2 ;;
  esac
done

if [ -z "$EXPECTED_SHA" ]; then
  EXPECTED_SHA="$(git rev-parse --verify 'refs/remotes/origin/main^{commit}' 2>/dev/null || git rev-parse HEAD)"
fi

if [ "$TRIGGER" -eq 1 ] && command -v systemctl >/dev/null 2>&1; then
  if systemctl --user list-unit-files ara-web-deploy.service 2>/dev/null | grep -q 'ara-web-deploy.service'; then
    echo "Triggering ara-web-deploy.service..."
    systemctl --user start ara-web-deploy.service
  fi
fi

deadline=$(( $(date +%s) + TIMEOUT_S ))
last_rev="<unreachable>"
while [ "$(date +%s)" -le "$deadline" ]; do
  if curl -fsS --max-time 5 "${URL%/}/health" >/dev/null 2>&1; then
    html="$(curl -fsS --max-time 5 "${URL%/}/" 2>/dev/null || true)"
    rev="$(printf '%s' "$html" | sed -n 's/.*<meta name="ara-revision" content="\([^"]*\)".*/\1/p' | head -n 1)"
    last_rev="${rev:-<missing ara-revision meta tag>}"
    if [ "$rev" = "$EXPECTED_SHA" ]; then
      echo "PASS ${URL%/} serves revision ${rev} and /health is OK"
      exit 0
    fi
  fi
  sleep 1
done

echo "FAIL ${URL%/} expected revision ${EXPECTED_SHA}, observed ${last_rev}" >&2
exit 1
