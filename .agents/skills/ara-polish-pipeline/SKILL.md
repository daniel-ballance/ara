---
name: ara-polish-pipeline
description: >-
  Orchestrate Ara's end-to-end 4-stage polish pipeline in strict order:
  (1) Code Tests -> (2) Formal Verification -> (3) UI (deterministic browser checks,
  adversarial QA via ui-qa-web/ui-qa-tui, and comparative UX benchmarking via ui-benchmark-t3)
  -> (4) Performance (offline benchmarks/run.py, real-browser WebKit/Chromium perf, and
  live/Phoenix telemetry). Trigger when asked to run a full polish pass, pre-release audit,
  or end-to-end quality verification across Ara.
---

# Ara 4-Stage Polish Pipeline

Run polish and quality passes in strict order so lower-cost, deterministic layers catch defects
before heavier live UI and performance runs execute:

```text
Stage 1: Code Tests  -->  Stage 2: Formal Verification  -->  Stage 3: UI  -->  Stage 4: Performance
```

For the fast, deterministic, zero-LLM gate across all four stages, run:

```bash
./scripts/polish-gate.sh                    # Stages 1 -> 2 -> 3 (browser smoke/perf) -> 4 (offline bench)
./scripts/polish-gate.sh --compare-t3       # Also compare Ara Web vs live T3 Code Web in Stage 3/4
./scripts/polish-gate.sh --strict-sync      # Fail Stage 2 if any formal-verify-* sync commit drifted
```

---

## Stage 1: Code Tests (Fast Unit, Typecheck, Build)

Catch syntax, type, contract, and unit regressions first (~15 s):

```bash
uv run pytest
npm --prefix ara-web run check
npm --prefix ara-web test
npm --prefix ara-web run build
```

Do not proceed to Stage 2 while Stage 1 is red.

---

## Stage 2: Formal Verification (TLA+ + Properties + Sync Drift)

Verify async lifecycles, serialization/reducer invariants, and sidebar lifecycle partitioning (~10 s):

```bash
./verification/check-sync.sh
./verification/run-tla.sh
uv run pytest -q ara-core/tests/test_sessions_properties.py ara-core/tests/test_canvas.py ara-core/tests/test_extensions_properties.py
(cd ara-web && npm test -- src/lib/stores/reducer.property.test.ts src/lib/threadLifecycle.property.test.ts)
```

- If `check-sync.sh` reports **DRIFTED** for any `formal-verify-*` skill, invoke
  `maintain-formal-verification-skill` to audit the diff, reconcile models/harnesses from the code,
  replay any failing traces live, mutation-check passes, and advance the sync commit.
- If a new race or high-risk pure transform lacks formal coverage, invoke
  `create-formal-verification-skill`.

---

## Stage 3: UI (Regressions -> Adversarial QA -> Comparative Craft)

UI polish is intentionally split into **three distinct sub-lanes** so bug oracles never blur with
subjective design benchmarks:

### 3a. Deterministic Browser Check (Zero LLM, ~30 s)
Verify zero console/page/request errors, overflow, chrome geometry, and real WebKit/Chromium
responsiveness before spending LLM turns:

```bash
node .agents/skills/ui-qa-web/scripts/browser-perf.mjs \
  --url http://127.0.0.1:8000 \
  --devices iphone-18-pro,desktop-1440 \
  --fail-on-errors
```

### 3b. Adversarial QA (`ui-qa-web` & `ui-qa-tui`)
Find and evidence real defects against live `ara serve` and server ground truth (`/health`,
`/threads/<id>/snapshot`, `git diff`) across Tier A real iOS Simulators and Tier B Playwright
matrices.
- **T3 Code Web role here:** Safari platform sanity-check oracle *only* (to distinguish iOS 27
  WebKit quirks from Ara bugs). Never file design differences as `QA-<n>` bugs.

### 3c. Comparative UX & Craft Benchmark (`ui-benchmark-t3`)
Run side-by-side visual and quantitative audits of **Ara Web** against **T3 Code Web**
(apples-to-apples Web platform peer) and **T3 Code Native** (mobile ergonomics & density benchmark)
on `iPhone 18 Pro`, `iPhone Duo` (folded/unfolded), `iPad Pro 13"`, and `Desktop 1440×900`.
- Classify findings as `ADOPT (Web-proven)`, `ADAPT (Native-inspired)`, `KEEP ARA`, or
  `WEBKIT LIMIT`.
- Consult `modern-web-guidance` before implementing any `ADAPT` web-native CSS/HTML pattern.
- Use `browser-demo-reel` when recording walkthroughs of shipped UI polish.

---

## Stage 4: Performance (Offline -> Real Browser -> Live Telemetry)

Use `ara-performance` to lock in latency, memory, render, and bundle budgets:

1. **Offline Regression Gate (~11 s):**
   ```bash
   uv run --offline --no-sync python benchmarks/run.py --compare /tmp/ara-bench-base.json --fail-on-regression
   ```
2. **Real-Browser WebKit/Chromium & Comparative Web Perf (Zero LLM, ~20 s):**
   ```bash
   node .agents/skills/ui-qa-web/scripts/browser-perf.mjs \
     --url http://127.0.0.1:8000 \
     --devices iphone-18-pro,desktop-1440 \
     --compare-t3 \
     --fail-on-errors
   ```
   Verify Ara Web (Svelte 5) stays fast and lean on FCP, interactive readiness, JS transfer KB,
   DOM nodes, reading viewport %, typing rAF frame times, and LoAF jank.
3. **Live & Trace Diagnostics:** Inspect `uv run ara perf --url http://127.0.0.1:8000` (or Arize
   Phoenix traces with `ARA_OTEL_ENABLED=true ARA_OTEL_CLIENT_PERF=true`) after major runtime or
   streaming changes.

---

## Ship Loop

Once all four stages pass, complete the `AGENTS.md` delivery loop (commit → merge to `main` →
push → sync `/home/danballance/Code/ara` → rebuild `ara-web/dist` → restart `ara-web.service` →
verify `/health`).
