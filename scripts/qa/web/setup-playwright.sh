#!/usr/bin/env bash
# One-time Playwright + axe install shared by all QA runs (cached under .qa-runs/.playwright).
# Prints the install dir. Safe to re-run; it is a no-op when already installed.
set -euo pipefail
REPO_ROOT="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
PW_DIR="$REPO_ROOT/.qa-runs/.playwright"
mkdir -p "$PW_DIR"
cd "$PW_DIR"
if [ ! -d node_modules/playwright ] || [ ! -d node_modules/@axe-core/playwright ]; then
  [ -f package.json ] || echo '{"name":"ara-qa-playwright","private":true}' > package.json
  npm i -D playwright @axe-core/playwright >/dev/null
fi
npx playwright install chromium >/dev/null 2>&1   # WebKit runs in a container: see pw-webkit.sh
echo "$PW_DIR"
