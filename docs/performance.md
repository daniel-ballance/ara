# Ara Performance Monitoring & Benchmarks

Ara collects performance data offline, visualizes GenAI traces and evaluations in Laminar, and exports standard OTLP signals to compatible collectors.

---

## 1. Collection Modes

Configured in [settings.py](../ara-core/src/ara/settings.py) via env vars, `.env`, or `[telemetry]` in `~/.config/ara/config.toml` / `.ara.toml`:

| Mode | Env Vars | What Runs |
|---|---|---|
| **Default (off)** | *(none)* | Existing lightweight operational logs only. No loop sampler, no RSS reads, no per-event timers, no browser beacons. |
| **Offline local perf** | `ARA_OTEL_PERF_LOCAL=true` | Full runtime timing, active-turn asyncio loop-lag sampler, RSS snapshots, enriched `turn.finish` JSONL, `GET /debug/perf`, `/perf`, `ara perf`, and TUI render metrics. Zero OTel SDK required. |
| **Laminar GenAI traces** | `ARA_OTEL_ENABLED=true` and `LMNR_PROJECT_API_KEY` | Exports GenAI traces to `https://api.lmnr.ai`. Set `LMNR_BASE_URL` to your self-hosted API origin. |
| **Browser root spans** | `ARA_OTEL_CLIENT_PERF=true` with OTLP enabled | Adds W3C `traceparent` from `ara-web` and exports sampled `ara.web.turn` root spans (`Browser → Hub → Worker → Turn`) plus `client.perf` JSONL records. |
| **Generic OTLP HTTP** | `ARA_OTEL_ENDPOINT=http://127.0.0.1:4318` | Exports to `/v1/traces`. Enable `ARA_OTEL_EXPORT_LOGS` or `ARA_OTEL_EXPORT_METRICS` to also export to `/v1/logs` or `/v1/metrics` on compatible collectors. |

Set the exporter endpoint and credentials together in the host environment or your user configuration. An explicit `ARA_OTEL_ENDPOINT` or `ARA_OTEL_API_KEY` also enables export. `ARA_OTEL_ENABLED=false` disables export, and enabling export without an endpoint or key selects `http://127.0.0.1:8001`. Span input and output require `ARA_OTEL_INCLUDE_CONTENT=true`.

Set `ARA_OTEL_VIEWER_URL` to the Laminar frontend project URL to enable **Open trace** links. For Docker, use `http://127.0.0.1:5667/project/<project-id>`. For Laminar Cloud, use `https://laminar.sh/project/<project-id>`.

Additional knobs:
- `ARA_OTEL_LOOP_LAG_INTERVAL_MS` (default `100`, range `10..10000`): sampling interval for the active-turn asyncio event-loop lag detector.
- `ARA_OTEL_CLIENT_PERF=true` (without OTel): enables `POST /telemetry/client` and `client.perf` JSONL collection without advertising `turnTraceContext` (preventing orphan parent spans when no trace exporter is active).
- Browser DevTools marks (independent of server upload): run `localStorage.setItem('ara.perf.devtools', '1')` in the browser console to emit `performance.mark`/`measure` entries visible in Chrome DevTools Performance recordings.

---

## 2. End-to-End Trace Waterfall & Key Metrics

With OTLP and `ARA_OTEL_CLIENT_PERF=true`, a single web turn produces one connected trace.

```text
ara.web.turn (CLIENT, browser root)
└─ HTTP POST /p/{project_id}/threads/{thread_id}/runs  (SERVER, hub)
   └─ ara.hub.proxy                                    (CLIENT, hub)
      ├─ [ara.hub.worker_spawn]                        (cold child launch + readiness)
      └─ HTTP POST /threads/{thread_id}/runs           (SERVER, worker)
         └─ ara.core.turn                              (INTERNAL)
            ├─ [ara.session.load]                      (cold disk load)
            ├─ Pydantic AI model / tool spans
            │  ├─ [ara.provider.cold_start]            (claude / google-ai connect or restart)
            │  ├─ [ara.mcp.connect]                    (external MCP server connect)
            │  └─ [ara.agent.load]                     (dynamic agent build)
            └─ [ara.session.save]                      (atomic disk persistence)
```

### Turn-Level Measurements (`ara.core.turn` & `turn.finish` JSONL)
- **`duration_ms`**: Total wall time of the turn segment (including in-run `AskUser` wait).
- **`approval_wait_ms`** vs. **`active_duration_ms`**: Union of overlapping in-run `AskUser` waits vs. `max(0, duration_ms - approval_wait_ms)` so human think-time never distorts system latency.
- **`deferred_approval_wait_ms`**: Matched inter-run gap between an interrupt ending and the approval resume starting (reported separately so neither turn's active duration is inflated).
- **`first_event_ms`** vs. **`ttft_ms`**: First non-synthetic model/tool event vs. first nonempty assistant-visible text token (`first_event` / `first_token` span events). `ttft_ms` is omitted on text-less tool-only turns.
- **`lock_wait_ms`**: Time waiting on the per-thread serialization lock.
- **`loop_lag_max_ms`**: Worst asyncio event-loop scheduling stall overlapping the turn (the sampler runs only while at least one measured turn is active — zero idle wakeups).
- **`rss_mb` / `peak_rss_mb`**: Process resident memory snapshot at turn end (`/proc/self/statm` on Linux + `ru_maxrss` peak).
- **`session_messages_count`, `session_bytes`, `session_load_ms`, `session_save_ms`, `agent_load_ms`, `tool_calls_count`**: I/O, history size, and top-level tool count.

### Client-Side Measurements (`ara-web` & `ara-tui`)
- **Web (`ara.web.turn` & `client.perf` JSONL):** `sse_first_event_ms`, `first_token_paint_ms` (rAF-then-macrotask after sanitized DOM commit in the visible viewport), `jank_count` / `jank_max_ms` (Long Animation Frames via `PerformanceObserver`), and CPU totals/maxes for `markdown`, `highlight`, and `timeline`.
- **TUI (`ara.tui.turn` & `tui.turn.finish` JSONL):** `first_visible_text_ms` (Textual `call_after_refresh` on a visible mounted assistant block), `queue_wait_ms`, `stream_elapsed_ms`, `events_per_s`, `markdown_update_{count,total_ms,max_ms}`, `action_batch_max_ms`, and coalesced `refresh_wait_max_ms` / `refresh_stall_count` (>50 ms).

---

## 3. Inspecting Performance Live & Offline

### Local & Remote CLI (`ara perf`)
```bash
# Summarize the last 50 turns from ~/.config/ara/logs/*.jsonl (including rotated .1..3 & worker logs)
uv run ara perf

# Filter by time window, model, agent, or service and show the 10 slowest turns
uv run ara perf --since 24h --agent ara --slow 10

# Query a live running `ara serve` (or a specific Hub project prefix)
uv run ara perf --url http://127.0.0.1:8000
uv run ara perf --url http://127.0.0.1:8000/p/scratch --token "$ARA_SERVER_TOKEN"

# Machine-readable JSON report
uv run ara perf --json
```

### Interactive Slash Command (`/perf`)
Works identically in `ara tui`, `ara-web`, and `POST /commands`:
- `/perf` — Summary of the last 50 measured turns in the current runtime (active turns, outcomes, Duration & TTFT P50/P95 with coverage `n`).
- `/perf slow` — The five slowest turns with run and thread IDs.

### HTTP Diagnostics (`GET /debug/perf`)
- Protected by the same Bearer token guard as all other routes when `ARA_SERVER_TOKEN` is set (open on loopback when unset).
- Supports `limit`, `since` (offset-aware ISO timestamp), `model`, `agent`, `service`, and `slow` query parameters. Returns `Cache-Control: no-store`.
- `OTelASGIMiddleware` and the Hub proxy exclude diagnostics requests from tracing.
- On a Hub, `GET /debug/perf` probes only already-running workers (never waking stopped projects or Scratch), and `GET /p/{stopped_project}/debug/perf` returns a `"stopped"` stub without spawning.

### Eval Performance Comparison (`ara eval`)
```bash
uv run ara eval -a py -m chatgpt:gpt-6.2-sol --laminar --group coding
uv run ara eval -a py -m chatgpt:gpt-6.2-sol --json
```

With `--laminar`, Ara publishes one evaluation per run. Each datapoint includes the benchmark input and output, overall and individual check scores, any available trace ID, and `metadata.perf` with per-case timing and token usage. Evaluation metadata includes per-target latency, TTFT, and throughput summaries. Use `--laminar-url` and `--laminar-api-key` to override the configured publishing destination and credential. Set `--group` to compare runs together.

To publish an existing Pydantic Evals `EvaluationReport`, await `publish_pydantic_eval_report_to_laminar(report, name=..., base_url=..., api_key=...)` from `ara.core.evals`. The helper preserves structured inputs and outputs with credential redaction. Failed cases are uploaded with an overall score of zero and a redacted error message.

### Query Laminar SQL

```bash
uv run ara perf --sql 'SELECT count(*) AS trace_count FROM traces' --json
```

SQL accepts a single read-only `SELECT`, including `WITH` expressions. Use `--url` and an explicit `--api-key` to query a different Laminar origin. For available tables and columns, see the [Laminar SQL reference](https://laminar.sh/docs/platform/sql-editor).

---

## 4. Repeatable Offline Benchmarks & Regression Gate

[benchmarks/run.py](../benchmarks/run.py) measures every non-LLM critical path offline in ~11 seconds with zero network calls or model requests:

| Workload | What It Measures |
|---|---|
| **CLI cold start & import hygiene** | Subprocess wall time for `ara --help` and `ara perf --help`, `-X importtime` top self-µs modules, and hard failure if forbidden heavy modules (`pydantic_ai`, `textual`, `ag_ui`, `starlette`, `uvicorn`, `httpx2`, `opentelemetry`, `fastmcp`, etc.) are eagerly imported. |
| **Agent YAML load (cold + warm)** | Cold subprocess and warm repeated `load_agent(..., model=TestModel())` for `py.yaml`, `review.yaml`, and `ara.yaml`. |
| **`SessionStore` scaling** | `save`, `load(sanitize=False)`, and `sanitize_resumed_messages` at 50, 500, and 2,000 messages plus 500→2,000 per-message linearity ratio. |
| **Runtime & SSE throughput** | Real `FunctionModel` streaming 2,048 deltas through `AraRuntime.stream_run` + `EventEncoder` with `perf_local=False` vs. `perf_local=True` (wall ms, events/s, RSS delta, and paired instrumentation overhead ratio). |
| **Web render compute** | Deterministic Vitest timing suite ([render.bench.test.ts](../ara-web/bench/render.bench.test.ts)) for `renderMarkdownToHtml`, `highlightToHtml` (fenced code + 400-line diff), `applyAguiEvent` replay, and `groupTimelineRows`. |
| **Production bundle size** | Deterministic gzip + raw byte totals for all Vite `assets/*.js` and `assets/*.css`. |

### Running & Comparing Baselines
```bash
# 1. Capture a baseline before your changes
uv run --offline --no-sync python benchmarks/run.py --output /tmp/ara-bench-base.json

# 2. Re-run after changes and fail CI if gated metrics regress
uv run --offline --no-sync python benchmarks/run.py \
  --compare /tmp/ara-bench-base.json \
  --fail-on-regression

# Faster Python-only iteration (compare only against another --skip-web baseline!)
uv run --offline --no-sync python benchmarks/run.py --skip-web --output /tmp/ara-py-base.json
uv run --offline --no-sync python benchmarks/run.py --skip-web --compare /tmp/ara-py-base.json --fail-on-regression

# Higher repeat count for tail-latency investigation
uv run --offline --no-sync python benchmarks/run.py --repeat 25
```

**Regression gate rules & exit codes:**
- Latency/throughput cases regress only when relative slowdown exceeds `--threshold-pct` (default `15%`) **and** absolute delta exceeds `--min-delta-ms` (default `5.0 ms` for ms cases).
- JS/CSS bundle totals regress when gzip size grows by more than `--max-bundle-growth-kb` (default `8 KiB`) per extension.
- Exit codes: `0` pass / informational, `1` gated regression with `--fail-on-regression`, `2` failed import-hygiene/correctness check or incompatible baseline (e.g., comparing `--skip-web` against a full baseline).

---

## 5. Deep Profiling When a Span Flags a Hotspot

Traces and `ara perf` identify *which* stage is slow; drop down to a profiler when you need *which line* inside that stage is hot:
- **Slow CLI startup:** `uv run python -X importtime -c "import ara.cli" 2>&1 | sort -k3 -n | tail -n 25`
- **Slow Python span / high `loop_lag_max_ms`:** attach `py-spy top --pid <pid>` or `py-spy record -o profile.svg --pid <pid>` while reproducing the turn.
- **Slow `ara-web` paint / LoAF jank:** enable `localStorage.setItem('ara.perf.devtools', '1')` and record a Chrome DevTools Performance trace to inspect Ara's marks alongside main-thread flamecharts.
