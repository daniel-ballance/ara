#!/usr/bin/env bash
# Stopping gate: run before writing REPORT.md. Exit 0 = you may write the report; 1 = keep testing.
#
# Passes only when plan.md + log.md exist AND either:
#   - the timebox has expired (ARA_QA_DEADLINE_EPOCH), or
#   - $RUN/BLOCKED.md exists, describing a hard blocker you could not work around (with evidence).
# Running out of Ara turns does NOT end the session: switch to zero-turn testing until the timebox ends.
set -euo pipefail
RUN_DIR="${1:?usage: qa-gate.sh <run-dir>}"
# shellcheck disable=SC1091
source "$RUN_DIR/env"
NOW=$(date +%s)
LEFT=$(( ARA_QA_DEADLINE_EPOCH - NOW ))
# Count turns from the server access log: TUI posts /ag-ui, the web posts /threads/<id>/runs.
TURNS=$(grep -cE '"POST /(ag-ui|threads/[^/ ]+/runs) HTTP' "$ARA_QA_LOG" 2>/dev/null || true)
LOG_ENTRIES=$(grep -cE '^\s*[-*] ' "$RUN_DIR/log.md" 2>/dev/null || true); LOG_ENTRIES=${LOG_ENTRIES:-0}
echo "elapsed: $(( (NOW - ARA_QA_STARTED_EPOCH) / 60 )) min, remaining: $(( LEFT > 0 ? LEFT / 60 : 0 )) min"
echo "ara turns: $TURNS / $ARA_QA_TURN_BUDGET"
echo "log.md entries: $LOG_ENTRIES"

missing=()
[ -s "$RUN_DIR/plan.md" ] || missing+=("plan.md")
[ -s "$RUN_DIR/log.md" ] || missing+=("log.md")
if [ ${#missing[@]} -gt 0 ]; then
  echo "GATE: FAIL. Missing ${missing[*]}. Write them before anything else."
  exit 1
fi
if [ -s "$RUN_DIR/BLOCKED.md" ]; then
  echo "GATE: PASS (blocked; see BLOCKED.md). The report must lead with the blocker."
  exit 0
fi
if [ "$LEFT" -le 0 ]; then
  echo "GATE: PASS. Write REPORT.md now."
  exit 0
fi
echo "GATE: FAIL. $(( LEFT / 60 )) min remain. Do not write the report."
if [ "$TURNS" -ge "$ARA_QA_TURN_BUDGET" ]; then
  echo "Ara turn budget is used up: send NO more prompts. Keep testing with zero-turn work on the threads"
  echo "you already have: reproduce open candidates from the server record, device/size sweeps, reload/replay,"
  echo "resume/fork, keyboard-only and screen-reader passes, chrome checks, parity between clients."
else
  echo "$(( ARA_QA_TURN_BUDGET - TURNS )) Ara turns remain. Pace them (about one every $(( LEFT / 60 / (ARA_QA_TURN_BUDGET - TURNS + 1) + 1 )) min)."
fi
echo "First reproduce any unconfirmed candidates in log.md, then take the next idea from plan.md."
exit 1
