#!/usr/bin/env bash
# Automated 4-stage Ara polish gate:
#   Stage 1: Code Tests          (pytest, svelte-check, vitest, vite build)
#   Stage 2: Formal Verification (check-sync.sh, run-tla.sh, Hypothesis + fast-check)
#   Stage 3: UI Browser Gate     (Playwright WebKit/Chromium health, overflow, chrome budget)
#   Stage 4: Performance Gate    (benchmarks/run.py + real-browser perf summary)
#
# Usage:
#   ./scripts/polish-gate.sh [--url http://127.0.0.1:8000] [--compare-t3]
#                            [--strict-sync] [--skip-browser] [--bench-compare FILE.json]
#                            [--bench-output FILE.json] [--stage 1|2|3|4|all]
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"

URL="${ARA_PERF_URL:-http://127.0.0.1:8000}"
COMPARE_T3=0
STRICT_SYNC=0
SKIP_BROWSER=0
BENCH_COMPARE=""
BENCH_OUTPUT=""
STAGE="all"

while [ $# -gt 0 ]; do
  case "$1" in
    --url) URL="${2:?missing value for --url}"; shift 2 ;;
    --compare-t3) COMPARE_T3=1; shift ;;
    --strict-sync) STRICT_SYNC=1; shift ;;
    --skip-browser) SKIP_BROWSER=1; shift ;;
    --bench-compare) BENCH_COMPARE="${2:?missing value for --bench-compare}"; shift 2 ;;
    --bench-output) BENCH_OUTPUT="${2:?missing value for --bench-output}"; shift 2 ;;
    --stage) STAGE="${2:?missing value for --stage}"; shift 2 ;;
    -h|--help)
      sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *) echo "Unknown flag: $1" >&2; exit 2 ;;
  esac
done

run_stage() {
  [ "$STAGE" = "all" ] || [ "$STAGE" = "$1" ]
}

S1="SKIP"; S2="SKIP"; S3="SKIP"; S4="SKIP"
SYNC_NOTE=""

if run_stage 1; then
  echo "================================================================"
  echo "STAGE 1: CODE TESTS"
  echo "================================================================"
  uv run pytest -q
  npm --prefix ara-web run check
  npm --prefix ara-web test
  npm --prefix ara-web run build
  S1="PASS"
fi

if run_stage 2; then
  echo ""
  echo "================================================================"
  echo "STAGE 2: FORMAL VERIFICATION"
  echo "================================================================"
  if [ "$STRICT_SYNC" -eq 1 ]; then
    ./verification/check-sync.sh
    SYNC_NOTE="in-sync"
  else
    if ./verification/check-sync.sh; then
      SYNC_NOTE="in-sync"
    else
      SYNC_NOTE="DRIFT WARNING (re-run with --strict-sync to gate)"
    fi
  fi
  ./verification/run-tla.sh
  uv run pytest -q \
    ara-core/tests/test_sessions_properties.py \
    ara-core/tests/test_canvas.py \
    ara-core/tests/test_extensions_properties.py
  (cd ara-web && npm test -- src/lib/stores/reducer.property.test.ts src/lib/threadLifecycle.property.test.ts)
  S2="PASS (${SYNC_NOTE})"
fi

if run_stage 3; then
  echo ""
  echo "================================================================"
  echo "STAGE 3: UI BROWSER GATE (Real WebKit/Chromium)"
  echo "================================================================"
  if [ "$SKIP_BROWSER" -eq 1 ]; then
    echo "Skipped (--skip-browser)."
    S3="SKIP"
  elif ! curl -fsS --max-time 3 "${URL}/health" >/dev/null 2>&1; then
    echo "WARN: ${URL}/health is not reachable; skipping Stage 3 live browser check (start ara serve or pass --url)." >&2
    S3="SKIP (server unreachable)"
  else
    BP_ARGS=(--url "$URL" --devices iphone-18-pro,desktop-1440 --fail-on-errors)
    if [ "$COMPARE_T3" -eq 1 ]; then
      BP_ARGS+=(--compare-t3)
    fi
    node .agents/skills/ui-qa-web/scripts/browser-perf.mjs "${BP_ARGS[@]}"
    S3="PASS"
  fi
fi

if run_stage 4; then
  echo ""
  echo "================================================================"
  echo "STAGE 4: PERFORMANCE GATE (Offline Benchmarks)"
  echo "================================================================"
  BENCH_ARGS=(run --offline --no-sync python benchmarks/run.py)
  if [ -n "$BENCH_OUTPUT" ]; then
    BENCH_ARGS+=(--output "$BENCH_OUTPUT")
  fi
  if [ -n "$BENCH_COMPARE" ]; then
    BENCH_ARGS+=(--compare "$BENCH_COMPARE" --fail-on-regression)
  fi
  uv "${BENCH_ARGS[@]}"
  S4="PASS"
fi

echo ""
echo "================================================================"
echo "POLISH PIPELINE SCORECARD"
echo "  1. Code Tests:          ${S1}"
echo "  2. Formal Verification: ${S2}"
echo "  3. UI Browser Gate:     ${S3}"
echo "  4. Performance Gate:    ${S4}"
echo "================================================================"
