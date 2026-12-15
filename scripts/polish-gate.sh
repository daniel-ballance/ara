#!/usr/bin/env bash
# Automated 5-stage Ara polish gate:
#   Stage 0: Deps, Vulns & Shims (inventory_deps.py OSV + GA check, npm audit, SHIM( count)
#   Stage 1: Code Tests          (hygiene, linters, pytest, svelte-check, vitest, vite build)
#   Stage 2: Formal Verification (check-sync.sh, run-tla.sh, Hypothesis + fast-check)
#   Stage 3: UI Gate             (Playwright WebKit/Chromium + TUI smoke Tier B/A2/A1)
#   Stage 4: Performance Gate    (benchmarks/run.py + real-browser perf summary)
#
# Usage:
#   ./scripts/polish-gate.sh [--url http://127.0.0.1:8000] [--compare-t3]
#                            [--fail-on-vulns] [--skip-deps] [--strict-sync]
#                            [--skip-browser] [--skip-tui] [--tui-tier b|a2|a1|auto] [--require-tui-tier]
#                            [--bench-compare FILE.json] [--bench-output FILE.json]
#                            [--stage 0|1|2|3|4|all]
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"

URL="${ARA_PERF_URL:-http://127.0.0.1:8000}"
COMPARE_T3=0
FAIL_ON_VULNS=0
SKIP_DEPS=0
STRICT_SYNC=0
SKIP_BROWSER=0
SKIP_TUI=0
TUI_TIER="b"
REQUIRE_TUI_TIER=0
BENCH_COMPARE=""
BENCH_OUTPUT=""
STAGE="all"

while [ $# -gt 0 ]; do
  case "$1" in
    --url) URL="${2:?missing value for --url}"; shift 2 ;;
    --compare-t3) COMPARE_T3=1; shift ;;
    --fail-on-vulns) FAIL_ON_VULNS=1; shift ;;
    --skip-deps) SKIP_DEPS=1; shift ;;
    --strict-sync) STRICT_SYNC=1; shift ;;
    --skip-browser) SKIP_BROWSER=1; shift ;;
    --skip-tui) SKIP_TUI=1; shift ;;
    --tui-tier) TUI_TIER="${2:?missing value for --tui-tier}"; shift 2 ;;
    --require-tui-tier) REQUIRE_TUI_TIER=1; shift ;;
    --bench-compare) BENCH_COMPARE="${2:?missing value for --bench-compare}"; shift 2 ;;
    --bench-output) BENCH_OUTPUT="${2:?missing value for --bench-output}"; shift 2 ;;
    --stage) STAGE="${2:?missing value for --stage}"; shift 2 ;;
    -h|--help)
      sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *) echo "Unknown flag: $1" >&2; exit 2 ;;
  esac
done

run_stage() {
  [ "$STAGE" = "all" ] || [ "$STAGE" = "$1" ]
}

S0="SKIP"; S1="SKIP"; S2="SKIP"; S3="SKIP"; S3_TUI="SKIP"; S4="SKIP"
SYNC_NOTE=""
CLEANUP_FILES=()
cleanup_temps() {
  if [ "${#CLEANUP_FILES[@]}" -gt 0 ]; then
    rm -f "${CLEANUP_FILES[@]}"
  fi
}
trap cleanup_temps EXIT

if run_stage 0; then
  echo "================================================================"
  echo "STAGE 0: DEPENDENCIES, VULNERABILITIES & SHIMS"
  echo "================================================================"
  if [ "$SKIP_DEPS" -eq 1 ]; then
    echo "Skipped (--skip-deps)."
    S0="SKIP"
  else
    DEP_JSON="$(mktemp)"
    CLEANUP_FILES+=("$DEP_JSON")
    DEP_ARGS=(scripts/deps/inventory_deps.py --no-uv-dry-run --format json)
    DEP_RC=0
    if [ "$FAIL_ON_VULNS" -eq 1 ]; then
      python3 "${DEP_ARGS[@]}" --fail-on-vulns > "$DEP_JSON" || DEP_RC=$?
    else
      python3 "${DEP_ARGS[@]}" > "$DEP_JSON" || DEP_RC=$?
    fi
    SUMMARY="$(python3 - "$DEP_JSON" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
py_out = sum(1 for p in (d.get("python") or {}).get("packages", []) if p.get("outdated"))
web_out = sum(1 for p in (d.get("web") or {}).get("packages", []) if p.get("outdated"))
sec = d.get("security") or {}
vulns = sec.get("vulnerabilities") or []
shims = d.get("shims") or []
print(f"outdated(py={py_out}, web={web_out}), osv_vulns={len(vulns)}/{sec.get('scanned', 0)}, shims={len(shims)}")
for v in vulns:
    print(f"  VULN [{v['ecosystem']}] {v['package']}=={v['version']}: {v['id']} ({v.get('severity') or '?'}) fixed={v.get('fixed')} — {v.get('summary','')[:80]}")
PY
)"
    echo "$SUMMARY"
    NPM_VULN_RC=0
    pnpm audit --audit-level=moderate --prod >/dev/null 2>&1 || NPM_VULN_RC=$?
    if [ "$DEP_RC" -ne 0 ] || { [ "$FAIL_ON_VULNS" -eq 1 ] && [ "$NPM_VULN_RC" -ne 0 ]; }; then
      echo "FAILED: Stage 0 detected security vulnerabilities (run scripts/deps/inventory_deps.py to inspect)." >&2
      exit 1
    fi
    FIRST_LINE="$(printf '%s\n' "$SUMMARY" | head -n 1)"
    S0="PASS (${FIRST_LINE})"
    rm -f "$DEP_JSON"
  fi
fi

if run_stage 1; then
  echo "================================================================"
  echo "STAGE 1: CODE TESTS"
  echo "================================================================"
  uv run -- python3 scripts/hygiene-check.py
  uv run ruff check ara-core ara-tui ara-mcp examples scripts benchmarks
  uv run ty check ara-core/src ara-tui/src ara-mcp/src --error-on-warning
  pnpm --filter @ara/ui run lint
  pnpm --filter ara-web run lint
  pnpm --filter ara-web run deadcode
  pnpm --filter ara-app run lint
  pnpm --filter ara-app run deadcode
  uv run pytest -q
  pnpm --filter ara-web run check
  pnpm --filter ara-web test
  pnpm --filter ara-web run build
  pnpm --filter ara-app run check
  pnpm --filter ara-app test
  pnpm --filter ara-app run build
  S1="PASS"
fi

if run_stage 2; then
  echo ""
  echo "================================================================"
  echo "STAGE 2: FORMAL VERIFICATION"
  echo "================================================================"
  SYNC_RC=0
  ./verification/check-sync.sh || SYNC_RC=$?
  if [ "$SYNC_RC" -eq 0 ]; then
    SYNC_NOTE="in-sync"
  elif [ "$SYNC_RC" -eq 1 ] && [ "$STRICT_SYNC" -eq 0 ]; then
    SYNC_NOTE="DRIFT WARNING (re-run with --strict-sync to gate)"
  else
    exit "$SYNC_RC"
  fi
  ./verification/run-tla.sh
  # Execute the exact property/invariant commands registered in verification/manifest.json.
  python3 - <<'PY'
import json, subprocess, sys
manifest = json.load(open("verification/manifest.json", encoding="utf-8"))
seen = set()
for area in manifest.get("areas", []):
    for cmd in area.get("commands", []):
        if cmd.startswith("./verification/run-tla.sh") or cmd in seen:
            continue
        seen.add(cmd)
        print(f"+ {cmd}", flush=True)
        res = subprocess.run(cmd, shell=True)
        if res.returncode != 0:
            sys.exit(res.returncode)
PY
  S2="PASS (${SYNC_NOTE})"
fi

if run_stage 3; then
  echo ""
  echo "================================================================"
  echo "STAGE 3: UI GATE (Real WebKit/Chromium + TUI Smoke)"
  echo "================================================================"
  if [ "$SKIP_BROWSER" -eq 1 ]; then
    echo "Browser gate skipped (--skip-browser)."
    S3="SKIP"
  elif ! curl -fsS --max-time 3 "${URL}/health" >/dev/null 2>&1; then
    echo "WARN: ${URL}/health is not reachable; skipping Stage 3 live browser check (start ara serve or pass --url)." >&2
    S3="SKIP (server unreachable)"
  else
    BP_ARGS=(--url "$URL" --devices iphone-18-pro,desktop-1440 --fail-on-errors)
    if [ "$COMPARE_T3" -eq 1 ]; then
      BP_ARGS+=(--compare-t3)
    fi
    node scripts/qa/web/browser-perf.mjs "${BP_ARGS[@]}"
    S3="PASS"
  fi
  if [ "$SKIP_TUI" -eq 1 ]; then
    echo "TUI smoke skipped (--skip-tui)."
    S3_TUI="SKIP"
  elif ! curl -fsS --max-time 3 "${URL}/health" >/dev/null 2>&1; then
    if [ "$REQUIRE_TUI_TIER" -eq 1 ]; then
      echo "ERROR: ${URL}/health is not reachable and --require-tui-tier is set; failing Stage 3 TUI smoke." >&2
      exit 1
    fi
    echo "WARN: ${URL}/health is not reachable; skipping Stage 3 live TUI smoke." >&2
    S3_TUI="SKIP (server unreachable)"
  else
    TUI_ARGS=(--url "$URL" --tier "$TUI_TIER")
    if [ "$REQUIRE_TUI_TIER" -eq 1 ]; then
      TUI_ARGS+=(--require-tier)
    fi
    if [ "$TUI_TIER" = "b" ]; then
      TUI_ARGS+=(--local-omarchy-fixture)
    fi
    TUI_JSON="$(mktemp)"
    CLEANUP_FILES+=("$TUI_JSON")
    TUI_RC=0
    python3 scripts/qa/tui/tui-smoke.py "${TUI_ARGS[@]}" > "$TUI_JSON" || TUI_RC=$?
    cat "$TUI_JSON"
    if [ "$TUI_RC" -ne 0 ]; then
      exit "$TUI_RC"
    fi
    TUI_EFF_TIER="$(python3 - "$TUI_JSON" <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1], "r", encoding="utf-8"))
    print(d.get("tier_effective") or "unknown")
except Exception:
    print("unknown")
PY
)"
    S3_TUI="PASS (tier=${TUI_EFF_TIER}, requested=${TUI_TIER})"
    rm -f "$TUI_JSON"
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
echo "  0. Deps/Vulns/Shims:    ${S0}"
echo "  1. Code Tests:          ${S1}"
echo "  2. Formal Verification: ${S2}"
echo "  3. UI Browser Gate:     ${S3}"
echo "  3b. UI TUI Smoke:       ${S3_TUI}"
echo "  4. Performance Gate:    ${S4}"
echo "================================================================"
