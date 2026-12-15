#!/usr/bin/env bash
# One-time Playwright + axe install shared across worktrees (reuses common-dir .qa-runs/.playwright).
# Prints the install dir. Safe to re-run; it is a no-op when already installed.
set -euo pipefail
HERE="$(cd -- "$(dirname "$0")" && pwd)"
REPO_ROOT="$(git -C "$HERE" rev-parse --show-toplevel)"
COMMON_GIT="$(git -C "$HERE" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
COMMON_ROOT=""
if [ -n "$COMMON_GIT" ]; then
  COMMON_ROOT="$(dirname "$COMMON_GIT")"
fi

if [ -n "${ARA_QA_PLAYWRIGHT_DIR:-}" ] && [ -d "$ARA_QA_PLAYWRIGHT_DIR/node_modules/playwright" ]; then
  PW_DIR="$ARA_QA_PLAYWRIGHT_DIR"
elif [ -d "$REPO_ROOT/.qa-runs/.playwright/node_modules/playwright" ] && [ -d "$REPO_ROOT/.qa-runs/.playwright/node_modules/@axe-core/playwright" ]; then
  PW_DIR="$REPO_ROOT/.qa-runs/.playwright"
elif [ -n "$COMMON_ROOT" ] && [ -d "$COMMON_ROOT/.qa-runs/.playwright/node_modules/playwright" ] && [ -d "$COMMON_ROOT/.qa-runs/.playwright/node_modules/@axe-core/playwright" ]; then
  PW_DIR="$COMMON_ROOT/.qa-runs/.playwright"
else
  PW_DIR="$REPO_ROOT/.qa-runs/.playwright"
  mkdir -p "$PW_DIR"
  cd "$PW_DIR"
  [ -f package.json ] || echo '{"name":"ara-qa-playwright","private":true}' > package.json
  npm i -D playwright @axe-core/playwright >/dev/null
fi

cd "$PW_DIR"
if ! node -e "const fs=require('node:fs'); const {chromium}=require('playwright'); process.exit(fs.existsSync(chromium.executablePath()) ? 0 : 1)" 2>/dev/null; then
  npx playwright install chromium >/dev/null 2>&1   # WebKit runs in a container: see pw-webkit.sh
fi
echo "$PW_DIR"
