# QA report: <charter(s)>, <web|tui|both>

- **Run dir:** `<ARA_QA_RUN_DIR>`
- **Commit under test:** `<git rev-parse --short HEAD>` (+ dirty? y/n)
- **Model under test:** `<ARA_QA_MODEL>` @ `<ARA_QA_EFFORT>`, agent `<ARA_QA_AGENT>`
- **Tooling:** iOS Simulator host (`<macOS / Xcode / iOS ver>`, `agent-device <ver>`), Playwright `<version>` / WebKit & Chromium `<version>`, TUI tier (`A1` | `A2` | `B`), input path (`cua-ghostty` | `omarchy-ssh-attached-pty` | `send-keys-k` | `local-fixture-pty` | `local-clean-pty`), host (`<omarchy/local>`), tmux `<version>`, Ghostty `<version>`, terminal size(s), root-table detector (`pass` | `fail` | `not run`)
- **Uncovered layers:** <explicitly list e.g. `Tier A1 Ghostty/Hyprland (cua unavailable)` or `none`>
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
- **Environment:** device/terminal size, orientation/pose, theme, permission mode, and **verification tier + input path**:
  - Web Apple devices: `real iOS Simulator (<iOS ver>, Safari tab | standalone PWA)` or `emulation only (Playwright WebKit | Chromium)`
  - TUI: `Tier A1 (Omarchy Cua + Ghostty <ver>, bare | nested tmux)` | `Tier A2 (Omarchy SSH attached-client tmux <ver>, pty | send-keys-k)` | `Tier B (local private tmux <ver>, omarchy-fixture | clean)` + host/remote SHA & any uncovered layers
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
applicable (or not tested — say which). Keep **real iOS Simulator** coverage separate from
**Playwright emulation** coverage and **standalone PWA** (Add to Home Screen) coverage. "Live run"
= a real Ara turn was run on that device (note `sim` or `emul`).

| Device | Simulator (P / L) | Standalone PWA | Emulation (P / L) | Rotate | Fold | Live run |
|--------|-------------------|----------------|-------------------|--------|------|----------|
| iPhone 17 | ✅ / ✅ | ✅ | ✅ / ✅ (webkit) | ✅ (sim) | — | portrait (sim) |
| iPhone Duo | ✅ / ❌ QA-2 | ❌ QA-5 | ✅ / ✅ (webkit) | ✅ (sim) | ✅ (sim) | portrait (sim) |
| iPad mini (A20 Pro) | ✅ / ❌ QA-4 | — | ✅ / ❌ QA-4 (webkit) | ❌ QA-4 (sim) | — | — |
| Desktop 1280×800 | — | — | — / ✅ (chromium) | — | — | landscape (emul) |

## Open leads

Every candidate must be either reproduced into a finding above or ruled out here with
evidence. A non-empty "still unknown" list means the session ran out of time; say why.

## Things that looked fine but felt fragile

<Optional: near-misses, flakiness, slow paths, confusing UX that isn't strictly a bug.>
