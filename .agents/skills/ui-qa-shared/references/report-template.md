# QA report: <charter(s)>, <web|tui|both>

- **Run dir:** `<ARA_QA_RUN_DIR>`
- **Commit under test:** `<git rev-parse --short HEAD>` (+ dirty? y/n)
- **Model under test:** `<ARA_QA_MODEL>` @ `<ARA_QA_EFFORT>`, agent `<ARA_QA_AGENT>`
- **Tooling:** Playwright `<version>` / Chromium `<version>`, tmux `<version>`, terminal size(s)
- **Time spent:** <minutes>, Ara turns used: <n>

## Summary

<2–4 sentences: overall quality signal, worst finding, and what you'd look at next.>

| ID | Sev | Surface | Title |
|----|-----|---------|-------|
| QA-1 | critical | web | … |

## Findings

### QA-1: <imperative, specific title>

- **Severity:** critical | major | minor | cosmetic
- **Surface:** web | tui | both. **Charter:** <name>
- **Environment:** viewport/terminal size, theme, browser, permission mode
- **Reproducibility:** always | n/m attempts | once (say which)

**Steps to reproduce**
1. …
2. …

**Expected:** …

**Actual:** …

**Evidence:** `evidence/QA-1-*.png`, `evidence/QA-1-trace.zip`, `evidence/<tui>-QA-1.txt`, and the
relevant lines from `ara-serve.log`, the console, or `/threads/<id>/events` (quote them).

**Notes / suspected cause (optional, clearly labelled as a guess):** file:line pointers if you
looked.

**Regression test:** `evidence/QA-1.spec.ts` / `evidence/test_qa_1.py` (if you wrote one; it must
fail today).

## Coverage

| Area / matrix cell | Status | Notes |
|--------------------|--------|-------|
| streaming @ 375×812 dark | ✅ covered | |
| approvals: keyboard-only | ⚠️ partial | ran out of time after deny path |
| tui resize storm | ❌ not covered | tmux unavailable |

### Device × orientation grid (web runs only)

One row per device in `ui-qa-web/scripts/devices.json`. Cell = ✅ clean / ❌ QA ids / ⚠️ partial / — not
applicable. "live" = a real Ara turn was run on that device (not only a matrix replay).

| Device | Portrait | Landscape | Rotate | Fold | Live run | Engine |
|--------|----------|-----------|--------|------|----------|--------|
| iPhone 17 | ✅ | ✅ | ✅ | — | portrait | webkit |
| iPad mini (A20 Pro) | ✅ | ✅ | ❌ QA-4 | — | — | webkit |

## Open leads

Every candidate must be either reproduced into a finding above or ruled out here with
evidence. A non-empty "still unknown" list means the session ran out of time; say why.

## Things that looked fine but felt fragile

<Optional: near-misses, flakiness, slow paths, confusing UX that isn't strictly a bug.>
