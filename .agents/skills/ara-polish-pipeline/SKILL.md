---
name: ara-polish-pipeline
description: >-
  Orchestrate Ara's end-to-end 5-stage polish pipeline in strict order:
  (0) Dependencies, Vulnerabilities & Shims (ara-dependency-audit: OSV/npm vuln scan,
  latest GA check, SHIM( retirement) -> (1) Code Tests -> (2) Formal Verification ->
  (3) UI (deterministic browser checks, adversarial QA via ui-qa-web/ui-qa-tui, and
  comparative UX benchmarking via ui-benchmark-t3) -> (4) Performance (offline
  benchmarks/run.py, real-browser WebKit/Chromium perf, and live telemetry and Laminar traces).
  Trigger when asked to run a full polish pass, pre-release audit, or end-to-end
  quality verification across Ara.
---

# Ara 5-Stage Polish Pipeline

Run polish and quality passes in strict order so dependency, hygiene, test, and formal checks settle before spending UI or benchmark effort:

```text
Stage 0: Deps, Vulns & Shims  -->  Stage 1: Hygiene & Code Tests  -->  Stage 2: Formal Verification  -->  Stage 3: UI  -->  Stage 4: Performance
```

Fast deterministic zero-LLM gate across all five stages:

```bash
./scripts/polish-gate.sh                    # Stages 0 -> 1 -> 2 -> 3 (browser smoke/perf) -> 4 (offline bench)
./scripts/polish-gate.sh --compare-t3       # Also compare Ara Web vs live T3 Code Web in Stage 3/4
./scripts/polish-gate.sh --fail-on-vulns    # Gate Stage 0 on any OSV/npm security vulnerability
./scripts/polish-gate.sh --strict-sync      # Gate Stage 2 if any formal-verify-* sync commit drifted
```

## Stage 0 — Dependencies, Vulnerabilities & Shims
**Skill:** [ara-dependency-audit](../ara-dependency-audit/SKILL.md)
- Scan OSV.dev + `npm audit`, prioritize security advisories first, review latest GA updates, and retire or tighten `SHIM(<upstream>):` workarounds (`make shims`).
- Roll approved groups safely via `ara-dependency-audit` before running Stages 1–4.

## Stage 1 — Code Hygiene, Typecheck, Tests & Build
Catch architectural drift, syntax, type, contract, and unit regressions first (~20 s):

```bash
make hygiene          # scripts/hygiene-check.py: file/function caps, boundary & test-discipline guards
make check            # svelte-check, vitest, ara-web build, pytest, git diff --check
```

Do not proceed to Stage 2 while Stage 1 is red.

## Stage 2 — Formal Verification (TLA+ + Properties + Sync Drift)
**Skills:** [formal-verify-hub](../formal-verify-hub/SKILL.md), [formal-verify-bridge](../formal-verify-bridge/SKILL.md), [formal-verify-extensions](../formal-verify-extensions/SKILL.md), [formal-verify-invariants](../formal-verify-invariants/SKILL.md), [maintain-formal-verification-skill](../maintain-formal-verification-skill/SKILL.md)

```bash
./verification/check-sync.sh
./verification/run-tla.sh
```

- Run each skill's Hypothesis / `fast-check` property suites when covered files changed.
- If `check-sync.sh` reports `DRIFTED`, run `maintain-formal-verification-skill` to audit diffs, reconcile models/harnesses, replay failures live, mutation-check passes, and advance sync commits. Use [create-formal-verification-skill](../create-formal-verification-skill/SKILL.md) for new uncovered races/invariants.

## Stage 3 — UI (Deterministic Smoke -> Adversarial QA -> Comparative Craft)
Keep bug oracles strictly separate from subjective design benchmarks:

1. **Deterministic browser & TUI smoke (zero LLM):**
   - Web: `node .agents/skills/ui-qa-web/scripts/browser-perf.mjs --url http://127.0.0.1:8000 --devices iphone-18-pro,desktop-1440 --fail-on-errors`
   - TUI (`--tier b|a2|a1|auto`, add `--require-tier` to gate on Omarchy Tier A2/A1 or `--local-omarchy-fixture` for offline root-table verification):
     `python3 .agents/skills/ui-qa-tui/scripts/tui-smoke.py --url http://127.0.0.1:8000 --tier auto`
     (When invoked via `./scripts/polish-gate.sh`, pair with `--tui-tier b|a2|a1|auto` once wired into the gate runner.)
2. **Adversarial QA:** [ui-qa-web](../ui-qa-web/SKILL.md) (real iOS Simulators + Playwright matrix) and [ui-qa-tui](../ui-qa-tui/SKILL.md) (real Omarchy Tier A2 attached-client tmux + Tier A1 Cua/Ghostty when isolated background seat is available + Tier B local private tmux; see `ui-qa-tui/references/omarchy-tiers.md`). Use T3 Code Web only as a Safari WebKit sanity-check oracle, never for subjective bug filings.
3. **Comparative UX & Craft:** [ui-benchmark-t3](../ui-benchmark-t3/SKILL.md) (`ADOPT` / `ADAPT` / `KEEP ARA` / `WEBKIT LIMIT`). Consult [modern-web-guidance](../modern-web-guidance/SKILL.md) before implementing web-native patterns, and [browser-demo-reel](../browser-demo-reel/SKILL.md) for walkthrough recordings.

## Stage 4 — Performance (Offline -> Real Browser -> Live Telemetry)
**Skill:** [ara-performance](../ara-performance/SKILL.md)
- Gate offline regressions (`benchmarks/run.py --compare ... --fail-on-regression`), real-browser WebKit/Chromium render & transfer budgets (`browser-perf.mjs --compare-t3 --fail-on-errors`), and live telemetry and Laminar traces (`ara perf --url http://127.0.0.1:8000`) per `ara-performance`.

## Ship Loop
Once all five stages pass, execute the `AGENTS.md` local delivery loop (commit -> merge to `main` -> push -> sync `/home/danballance/Code/ara` -> rebuild `ara-web/dist` -> restart `ara-web.service` -> verify `/health`).
