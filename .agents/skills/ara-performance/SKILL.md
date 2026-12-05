---
name: ara-performance
description: |
  Run, inspect, and diagnose performance across Ara (Python runtime, Hub/workers, TUI, Svelte web client, and offline benchmarks).
  Trigger when asked to measure performance, run benchmarks, compare before/after performance of a change, investigate slow turns/TTFT/startup/loop-lag/UI jank, inspect Arize Phoenix traces or `ara perf` output, or verify lazy-import/bundle budgets.
---

# Ara Performance Monitoring & Benchmarking

Use this skill to measure, compare, and diagnose performance across `ara-core`, `ara-tui`, and `ara-web` using Ara's built-in telemetry, diagnostics, and offline benchmark suite. Full architectural reference: `docs/performance.md`.

## Quick Decision Tree

| Goal | Workflow |
|---|---|
| Check if a code change regressed startup, YAML load, sessions, SSE, web render, or bundle size | **Workflow 1: Offline Benchmarks** |
| See recent turn latency, TTFT, loop lag, worker spawns, or slowest turns (no Phoenix needed) | **Workflow 2: Local & Live `ara perf` / `/debug/perf`** |
| Trace a full interactive turn (`Browser → Hub → Worker → Turn → LLM/Tools`) or compare models | **Workflow 3: Arize Phoenix & `ara eval`** |
| Find the exact Python module/function or browser frame behind a slow span | **Workflow 4: Deep Profiling** |
| Measure real WebKit/Chromium FCP, transfer KB, chrome budget, rAF typing jank, or compare vs. T3 Code Web | **Workflow 5: Real-Browser WebKit/Chromium Perf** |

---

## Workflow 1: Offline Regression Benchmarks (`benchmarks/run.py`)

Best for deterministic, fast (~11 s), zero-LLM before/after comparisons and CI hygiene checks.

### Step 1: Capture a Baseline
```bash
uv run --offline --no-sync python benchmarks/run.py --output /tmp/ara-bench-base.json
```
For Python-only iteration (skips Vitest render + Vite bundle):
```bash
uv run --offline --no-sync python benchmarks/run.py --skip-web --output /tmp/ara-bench-py.json
```
*(Important: `--skip-web` reports can only be compared against another `--skip-web` baseline; comparing against a full baseline exits `2`.)*

### Step 2: Compare After Changes
```bash
uv run --offline --no-sync python benchmarks/run.py \
  --compare /tmp/ara-bench-base.json \
  --fail-on-regression
```
- **Gate criteria:** Flags latency/throughput regressions only when degradation exceeds **both** `--threshold-pct` (default `15%`) and `--min-delta-ms` (default `5.0 ms` for ms metrics). Bundle totals gate on `--max-bundle-growth-kb` (default `8 KiB` gzip per extension).
- **Tail investigation:** Pass `--repeat 25` when investigating noisy P95 tails.
- **Exit codes:** `0` = pass/informational, `1` = gated regression (`--fail-on-regression`), `2` = failed import-hygiene/correctness check or incompatible baseline.
- **Cleanup:** Remove temporary `/tmp/ara-bench*.json` files when finished unless the user asked to keep them.

### What Hygiene Checks Enforce
- `ara --help` and `ara perf --help` must never eagerly import `pydantic_ai`, `textual`, `ag_ui`, `starlette`, `uvicorn`, `httpx2`, `opentelemetry`, `claude_agent_sdk`, `acp`, `fastmcp`, `fastmcp_tasks`, or `fastmcp_events`.
- `SessionStore` 500→2,000 per-message scaling stays linear (~1.0×).
- `perf_local=True` vs. `perf_local=False` SSE throughput confirms enabled produces a sample, disabled does not, and overhead stays small (~2–4%).

---

## Workflow 2: Local & Live Diagnostics (`ara perf`, `/perf`, `GET /debug/perf`)

### Enable Offline Collection (Zero OTel / Zero Phoenix)
```bash
ARA_OTEL_PERF_LOCAL=true uv run ara serve
# or in ~/.config/ara/config.toml / .ara.toml:
# [telemetry]
# perf_local = true
```

### Inspect Logs or Live Server
```bash
# Offline: scans ~/.config/ara/logs/*.jsonl + sibling worker logs + rotated .1..N
uv run ara perf --since 24h --slow 10
uv run ara perf --agent ara --model chatgpt:gpt-6.2-sol --json

# Live server or Hub project (never wakes stopped workers)
uv run ara perf --url http://127.0.0.1:8000
uv run ara perf --url http://127.0.0.1:8000/p/scratch --token "$ARA_SERVER_TOKEN"
```

### Interactive Slash Command
In `ara tui` or `ara-web`:
- `/perf` — Recent 50 turns summary (active turns, outcomes, Duration & TTFT P50/P95 with coverage `n`).
- `/perf slow` — 5 slowest turns with run/thread IDs and Phoenix trace links (when configured).

### How to Read the Output
- **High `duration_ms` but low `active_duration_ms`:** Human spent time on `AskUser` (`approval_wait_ms`) — not system slowness.
- **High `ttft_ms` and high `first_event_ms`:** Provider/network latency, cold `ara.provider.cold_start`, cold `ara.hub.worker_spawn`, or `lock_wait_ms` on a busy thread.
- **High `loop_lag_max_ms` (>50 ms):** Synchronous CPU or disk I/O blocking the asyncio event loop during a turn.
- **Growing `session_load_ms` / `session_save_ms` + `session_bytes`:** Long thread history needs compaction (`/compact`).

---

## Workflow 3: End-to-End Arize Phoenix Tracing & `ara eval`

### Start Local Phoenix & Run Ara With Full Tracing
```bash
uv sync --extra telemetry
docker run -d --name ara-phoenix -p 127.0.0.1:6006:6006 -p 127.0.0.1:4317:4317 \
  -e PHOENIX_ENABLE_AUTH=false docker.io/arizephoenix/phoenix:latest

# Traces + browser root spans (`ara.web.turn` -> Hub -> Worker -> `ara.core.turn` -> LLM/Tools)
ARA_OTEL_ENABLED=true ARA_OTEL_CLIENT_PERF=true uv run ara serve
```
*(Keep `ARA_OTEL_EXPORT_METRICS=false` with Phoenix since Phoenix ingests traces, not OTLP metrics. For Grafana LGTM/Prometheus/Logfire, point `ARA_OTEL_ENDPOINT=http://127.0.0.1:4318` and set `ARA_OTEL_EXPORT_METRICS=true`.)*

### Compare Models / Agents With `ara eval`
```bash
uv run ara eval -a py -m chatgpt:gpt-6.2-sol --phoenix
uv run ara eval -a py -m chatgpt:gpt-6.2-sol --json
```
Check `latency_p50_ms`, `latency_p95_ms`, `ttft_p50_ms`, `ttft_p95_ms`, `avg_tokens_per_sec`, `tool_calls_count`, and `metadata.perf` in Phoenix experiments and trace annotations.

---

## Workflow 4: Deep Profiling a Specific Hotspot

Once `ara perf`, Phoenix, or `benchmarks/run.py` isolates the slow stage:

1. **CLI startup / eager imports:**
   ```bash
   uv run python -X importtime -c "import ara.cli" 2>&1 | sort -k3 -n | tail -n 25
   ```
2. **Python CPU / blocking event loop:**
   - Run `py-spy top --pid <pid>` or `py-spy record -o /tmp/ara-flame.svg --pid <pid>` on the slow worker.
3. **Browser render / paint / LoAF jank (`ara-web`):**
   - Check `client.perf` JSONL records (`markdown_*`, `highlight_*`, `timeline_*`, `jank_count`, `jank_max_ms`, `first_token_paint_ms`).
   - Run `localStorage.setItem('ara.perf.devtools', '1')` in DevTools console and capture a Performance profile to see Ara's marks alongside main-thread flamecharts.
   - Re-run just the web compute benchmark:
     ```bash
     ARA_BENCH_OUT=/tmp/web-bench.json npm --prefix ara-web run bench
     ```

---

## Workflow 5: Real-Browser WebKit/Chromium Render & Comparative Web Perf

Bridges the gap between Vitest jsdom benchmarks (`benchmarks/run.py`) and live simulator QA (`ui-qa-web`) with zero LLM turns. Measures real WebKit (mobile) and Chromium (desktop) FCP, time-to-interactive composer, JS/CSS payload KB, DOM node count, header/composer chrome budget (`Read%`), worst-case typing `requestAnimationFrame` gap, LoAF/long-task jank, CLS, and console/page errors.

```bash
# Ara Web standalone (against local ara-web.service or any running server)
node .agents/skills/ui-qa-web/scripts/browser-perf.mjs \
  --url http://127.0.0.1:8000 \
  --devices iphone-18-pro,desktop-1440 \
  --fail-on-errors

# Optional side-by-side comparison against live T3 Code Web (auto-pairs via `t3 pair --base-dir ~/.t3`)
node .agents/skills/ui-qa-web/scripts/browser-perf.mjs \
  --url http://127.0.0.1:8000 \
  --devices iphone-18-pro,desktop-1440 \
  --compare-t3 \
  --output /tmp/ara-browser-perf.json \
  --fail-on-errors
```

*(Keep `benchmarks/run.py` offline and self-contained; use `--compare-t3` only for interactive polish/benchmark runs when your local T3 Code server is running.)*

---

## Guardrails When Changing Perf Instrumentation

- **Preserve leaf-module laziness:** `ara/perf.py`, `ara/perf_summary.py`, and `ara/client_perf.py` must NEVER import `ara.core`, `textual`, `pydantic_ai`, `starlette`, `httpx2`, or `opentelemetry` eagerly (`ara/core/__init__.py` eagerly imports `a2ui` and `plugins`).
- **Never force collection on:** Reading `GET /debug/perf` or `/perf` must use `RuntimePerf.snapshot()` / `recent()` and must never attach a permanent subscriber.
- **No content or secret leaks:** Never put prompts, deltas, tool outputs, URLs, or raw exception text into perf fields or OTel metric dimensions.
- **Rebuild web bundle:** After editing `ara-web/src/`, run `npm --prefix ara-web run check && npm --prefix ara-web test && npm --prefix ara-web run build`.
- **Re-verify after perf changes:** Run `uv run pytest` and `uv run --offline --no-sync python benchmarks/run.py`.
