# Ara

Minimal, YAML-driven [Pydantic AI](https://ai.pydantic.dev/) agents with [Pydantic AI Harness](https://github.com/pydantic/pydantic-ai) capabilities, **Code Mode** (eager + speculative execution), a standalone Pi-inspired **Textual AG-UI 1.0 TUI** (`ara-tui`), a **Svelte 5 AG-UI 1.0 + A2UI Web UI** (`ara-web`), a UI-free **AG-UI 1.0 server & multi-project hub** (`ara serve`), a portable **Extension / `uv` Overlay Package / Unified Theme** system, and cleanly separated subscription vs. API-key providers.

## Requirements

- **Python 3.15+** (uses PEP 810 `lazy import`)
- **[`uv`](https://docs.astral.sh/uv/)**

## Installation

Install the core package plus whichever provider extras you want:

```bash
# Everything (recommended)
uv sync --extra all

# Or pick individual optional extras:
uv sync --extra chatgpt     # OpenAI ChatGPT subscription (chatgpt:)
uv sync --extra x           # SpaceXSI / xAI The X Subscription (x:)
uv sync --extra claude      # Anthropic Claude subscription via Claude Agent SDK + FastMCP (claude:)
uv sync --extra google-ai   # Google Antigravity via ACP + FastMCP (google-ai:)
uv sync --extra mcp         # Reference FastMCP 4 (MCP 2.0) server + Tasks/Events shims
uv sync --extra telemetry   # OpenTelemetry SDK + OTLP HTTP exporters (traces, logs, metrics, GenAI semconv)
```

*(If you also want metered `xai:` API-key access via Pydantic AI's built-in xAI provider, add `xai-sdk`: `uv add xai-sdk`. The `openai`, `anthropic`, and `google-genai` SDKs are already included.)*

## Quick Start

```bash
# 1. Check provider install & sign-in status
uv run ara providers

# 2. Sign in to any subscription provider you need
uv run ara login chatgpt    # PKCE OAuth (also falls back to ~/.codex/auth.json)
uv run ara login x          # OAuth 2.0 Device Code flow (The X Subscription)
uv run ara login claude     # runs `claude auth login` (uses system Claude Code or SDK bundled binary)
uv run ara login google-ai  # runs `agy acp --login`

# 3. Launch Ara's Textual AG-UI TUI
uv run ara
uv run ara -a py -m claude:claude-sonnet-5-5
uv run ara -m x:grok-4.5
uv run ara -m chatgpt:gpt-6.2-astra
uv run ara -m google-ai:gemini-4-neon
```

## Subscription vs. API-Key Providers

Ara uses distinct provider prefixes for subscription-backed access so (1) billing paths never mix and (2) OpenTelemetry / Logfire metrics stay cleanly separated from metered API usage.

| Backend | Subscription Prefix | Auth Mechanism | Metered API Prefix | API Key Env Var |
|---|---|---|---|---|
| OpenAI | `chatgpt:<model>` | PKCE OAuth (`OpenAICodexProvider`, `~/.codex/auth.json` fallback) | `openai:<model>` | `OPENAI_API_KEY` |
| SpaceXSI / xAI | `x:<model>` | OAuth 2.0 Device Code (`auth.x.ai` → `api.x.ai/v1`) | `xai:<model>` | `XAI_API_KEY` *(needs `xai-sdk`)* |
| Anthropic | `claude:<model>` | Claude Agent SDK driving stripped-down Claude Code + FastMCP | `anthropic:<model>` | `ANTHROPIC_API_KEY` |
| Google | `google-ai:<model>` | ACP (`agy acp`) driving stripped-down Antigravity + FastMCP | `google:<model>` | `GEMINI_API_KEY` or `GOOGLE_API_KEY` |

### Using Metered API Keys (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `XAI_API_KEY`)

Export keys in your shell or put them in `.env` (loaded automatically on launch), then select the standard Pydantic AI provider prefix:

```bash
export ANTHROPIC_API_KEY="sk-ant-..."
uv run ara -m anthropic:claude-sonnet-5-5

export OPENAI_API_KEY="sk-..."
uv run ara -m openai:gpt-5

export GEMINI_API_KEY="..."
uv run ara -m google:gemini-4-neon

export XAI_API_KEY="xai-..."   # requires `uv add xai-sdk`
uv run ara -m xai:grok-4.5
```

You can have **both** API keys and subscription logins configured at the same time—`claude:` unconditionally masks `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` (`""`) in the Claude Code subprocess and `google-ai:` unconditionally strips `GEMINI_API_KEY`/`GOOGLE_API_KEY` from the `agy acp` subprocess, while leaving your shell environment untouched for `anthropic:` / `google:` / `openai:` / `xai:`.

## CLI Reference

```bash
# Interactive Textual AG-UI TUI
uv run ara                                           # launch TUI in-process
uv run ara -a py                                     # launch ara-core/src/ara/agents/py.yaml
uv run ara -a review                                 # launch hard read-only code review agent
uv run ara -m chatgpt:gpt-6.2-sol                    # override model for this launch
uv run ara -c                                        # continue the latest session in cwd
uv run ara --resume <id>                             # resume a saved session by ID or prefix
uv run ara -p "Summarize pyproject.toml"             # submit an initial prompt on launch
uv run ara --permission-mode read-only               # permission mode: full | auto | read-only
uv run ara --url http://127.0.0.1:8000/ag-ui --token "$ARA_SERVER_TOKEN"

# Headless scripting & pipes (UI-free stdout)
uv run ara run "Explain pyproject.toml"
echo "Find TODOs" | uv run ara run -a review --json  # stream raw AG-UI 1.0 NDJSON events

# Remote AG-UI 1.0 server + Web UI (`ara-web`)
make setup                                           # uv sync + npm ci + build ara-web/dist/
make web                                             # build ara-web/dist/ if needed and start ara serve
make web AGENT=py MODEL=chatgpt:gpt-6.1-terra        # launch Web UI with specific agent & model
make dev                                             # run ara serve + Vite HMR at http://localhost:5173
uv run ara serve --host 127.0.0.1 --port 8000 --token "$ARA_SERVER_TOKEN"
# Open http://127.0.0.1:8000/ in your browser (run `make help` for all Makefile targets)

# Extensions, packages & workspace trust
uv run ara pkg install <spec> [-e]                   # install a package into ~/.config/ara/overlay/
uv run ara pkg list [--json]                         # list installed overlay packages & entry points
uv run ara pkg check [path] [--json]                 # validate workspace/user extensions without starting a session
uv run ara pkg enable|disable <name> [--workspace]   # toggle an extension in user or workspace config
uv run ara pkg update|remove <name>                  # update or remove an overlay package
uv run ara trust [path] [--revoke]                   # approve or revoke operator trust for workspace code

# Sessions, logs, evals, agents, and providers
uv run ara sessions [--all] [-q <query>]             # list or search saved sessions
uv run ara sessions show <id>                        # inspect session metadata & transcript
uv run ara sessions fork <id> [--title "..."]        # branch a session into a new ID
uv run ara sessions delete <id>                      # delete a saved session
uv run ara logs [-n 30] [--level ERROR] [--trace id] # merged correlated JSONL logs
uv run ara perf [--since 24h] [--url ...] [--json]   # summarize turn latency, TTFT, loop lag & spawns
uv run ara eval -a py -m chatgpt:gpt-6.2-sol --laminar  # run coding evals and publish to Laminar
uv run ara list                                      # list built-in, user, package & trusted workspace agent specs
uv run ara providers [--models]                      # show provider status & live catalogs
uv run ara login <chatgpt|x|claude|google-ai>        # sign in to a subscription provider
```

In-TUI and Web slash commands include `/model`, `/resume`, `/fork`, `/sessions`, `/canvas`, `/mcp`, `/trace`, `/logs`, `/perf`, `/mode`, `/theme`, `/tools`, `/thinking`, `/plugins`, `/trust`, `/reload`, `/copy`, `/clear`, and live `/` + `@file` autocomplete.

## Unified Logging, OpenTelemetry GenAI, Performance & Laminar

Ara writes trace-correlated `0600` rotating JSONL logs across `ara-core`, `ara-tui`, and `ara-cli` under `~/.config/ara/logs/` (inspectable via `ara logs` or `/logs`) with pre-fan-out secret redaction. For deep runtime, browser, TUI, and offline benchmark performance workflows (`ara perf`, `/perf`, `GET /debug/perf`, `ARA_OTEL_PERF_LOCAL`, `ARA_OTEL_CLIENT_PERF`, and `benchmarks/run.py`), see [docs/performance.md](docs/performance.md).

Set `LMNR_PROJECT_API_KEY` in Ara's environment to send OpenTelemetry GenAI traces to your [Laminar](https://laminar.sh) project.

```bash
uv sync --extra telemetry
uv run ara run -a py -m chatgpt:gpt-6.2-sol "Summarize pyproject.toml"
uv run ara eval -a py -m chatgpt:gpt-6.2-sol --laminar --group coding
uv run ara perf --sql 'SELECT count(*) AS trace_count FROM traces' --json
```

For self-hosted Laminar, set `LMNR_BASE_URL` to the API origin and `ARA_OTEL_VIEWER_URL` to the frontend origin. Ara uses `http://127.0.0.1:8001` when OTLP is explicitly enabled without a URL or key. Set `ARA_OTEL_ENDPOINT` to use any OTLP HTTP collector and `ARA_OTEL_INCLUDE_CONTENT=true` to opt in to span input and output capture.

## Extensions, Packages, Unified Themes & Customizations

Ara separates **portable Core Extensions** (`Extension`, `Host`, typed Pydantic `ui.*` A2UI components, zero-token direct actions, refcounted hot-reload, prompt templates, skills, and `uv` overlay packages via `ara pkg`) from **unified TOML themes** (`.ara/themes/*.toml` shared by both `ara-tui` and `ara-web`) and **interface-only customizations** (`.ara/tui/` Textual renderers/styles and `.ara/web/` Bearer-authenticated CSS & ESM modules). Project-local executable surfaces are protected by operator-owned workspace trust (`ara trust` / `/trust`). See [docs/extensions.md](docs/extensions.md) for the complete authoring guide.

## Formal Verification & Testing

Ara pairs TLA+ / TLC model checking for async concurrency protocols (`ProjectHub` worker lifecycle, `FastMCPToolBridge` tool handoff, and `ExtensionReload` generation refcounting/shutdown) with Hypothesis (Python) and `fast-check` (TypeScript) property suites. See [verification/README.md](verification/README.md) for details:

```bash
make hygiene                                         # static modularity, boundary & test-discipline guardrails
make check                                           # svelte-check, vitest, ara-web build, pytest, git diff --check
./verification/check-sync.sh && ./verification/run-tla.sh  # formal sync drift & TLA+ / TLC checks
```

## Configuration

### Agent Specs ([ara-core/src/ara/agents/](ara-core/src/ara/agents/))

[ara-core/src/ara/main.py](ara-core/src/ara/main.py) dynamically resolves any `pydantic_ai_harness` capability listed in YAML (with compatibility shims quarantined under [ara-core/src/ara/_shims/main/](ara-core/src/ara/_shims/main/)), so you can edit [ara.yaml](ara-core/src/ara/agents/ara.yaml) or [py.yaml](ara-core/src/ara/agents/py.yaml) without modifying Python.

### Configuration Files & Environment Variables ([ara-core/src/ara/settings.py](ara-core/src/ara/settings.py))

Managed via `pydantic-settings` with precedence `env > .env > ./.ara.toml > ~/.config/ara/config.toml > defaults`:

| Variable | Default | Purpose |
|---|---|---|
| `ARA_AGENT` | `ara` | Default agent YAML spec name (built-in, trusted workspace, user, or package; see `ara list`) |
| `ARA_MODEL` | `None` | Default model override |
| `ARA_CONFIG_DIR` | `~/.config/ara` | Per-user config & credential fallback directory |
| `ARA_TUI_THEME` | `ara` | Default TUI theme name |
| `ARA_TUI_PERMISSION_MODE` | `auto` | Default permission mode (`full`, `auto`, `read-only`) |
| `ARA_TUI_URL` | `None` | Default AG-UI HTTP SSE endpoint for `ara` |
| `ARA_TUI_TOKEN` | `None` | Bearer token for `ara --url` (falls back to `ARA_SERVER_TOKEN`) |
| `ARA_SERVER_HOST` / `ARA_SERVER_PORT` | `127.0.0.1` / `8000` | Default bind host and port for `ara serve` |
| `ARA_SERVER_TOKEN` | `None` | Optional Bearer token protecting all `ara serve` routes *(prefer env var over `--token` CLI flag)* |
| `ARA_SERVER_CORS_ORIGINS` | `[]` | Comma-separated (or JSON array) allowed CORS origins for `ara serve` |
| `ARA_SERVER_WEB_DIR` | `ara-web/dist` | Optional directory containing a built `ara-web` bundle (`index.html`) served at `/` |
| `ARA_OTEL_ENABLED` | `None` | Auto-enable OTLP when an endpoint or key is configured. Set `false` to disable OTLP. |
| `ARA_OTEL_ENDPOINT` | `https://api.lmnr.ai` with a key, otherwise `http://127.0.0.1:8001` | OTLP HTTP base or `/v1/traces` endpoint. Aliases are `OTEL_EXPORTER_OTLP_ENDPOINT` and `LMNR_BASE_URL`. |
| `ARA_OTEL_API_KEY` | `None` | Bearer credential (`LMNR_PROJECT_API_KEY`). Explicit OTLP `Authorization` headers take precedence. |
| `ARA_OTEL_HEADERS` | `None` | Comma-separated OTLP `name=value` headers (`OTEL_EXPORTER_OTLP_HEADERS`). |
| `ARA_OTEL_VIEWER_URL` | `https://laminar.sh` for Laminar Cloud | Optional viewer URL. Self-hosted configurations default to the endpoint origin. |
| `ARA_OTEL_PROJECT_NAME` | `ara` | `ara.project` resource attribute. |
| `ARA_OTEL_INCLUDE_CONTENT` | `false` | Opt-in prompt/completion/I-O capture on OTel GenAI spans |
| `ARA_OTEL_GENAI_VERSION` | `6` | Pydantic AI OTel GenAI semantic convention version (`5` or `6`) |
| `ARA_OTEL_PERF_LOCAL` | `false` | Collect local runtime/TUI timing, loop-lag & RSS metrics into JSONL + `/debug/perf` without OTel |
| `ARA_OTEL_LOOP_LAG_INTERVAL_MS` | `100` | Sampling interval (ms) for active-turn asyncio event-loop lag monitoring |
| `ARA_OTEL_CLIENT_PERF` | `false` | Enable `POST /telemetry/client` browser beacons and `ara.web.turn` root spans. |
| `ARA_OTEL_EXPORT_LOGS` / `ARA_OTEL_EXPORT_METRICS` | `false` / `false` | Send structured logs or counters and histograms to a collector that supports those signals. |
| `ARA_LOG_LEVEL` / `ARA_LOG_FILE` | `INFO` / `~/.config/ara/logs/<svc>.jsonl` | Unified JSONL logging level and optional path override |
| `ARA_NO_OVERLAY` | `false` | Disable Ara's user-level `uv` package overlay (`~/.config/ara/overlay/`) |
| `ARA_TRUST_PROJECT` | `false` | Process-env override approving workspace code without `ara trust` *(blocked in workspace `.env` / `.ara.toml`)* |
| `ARA_TRUST_PROJECT_MCP` | `false` | Legacy MCP-only approval for project `.mcp.json` *(never upgrades to Python/TUI/Web trust)* |
| `ARA_CHATGPT_CODEX_HOME` / `CODEX_HOME` | `~/.codex` | Codex CLI credential directory fallback for `chatgpt:` |
| `ARA_X_AUTH_URL` | `https://auth.x.ai` | OAuth issuer for `x:` |
| `ARA_X_CLIENT_ID` | *(public xAI CLI ID)* | OAuth client ID for `x:` |
| `ARA_X_BASE_URL` | `https://api.x.ai/v1` | Inference base URL for `x:` |
| `ARA_CLAUDE_CLI_PATH` | `None` | Explicit `claude` binary path |
| `ARA_CLAUDE_EFFORT` | `None` | Default Claude effort level |
| `ARA_GOOGLE_AI_CLI_PATH` | `None` | Explicit `agy` binary path |
| `ARA_GOOGLE_AI_DISABLE_TELEMETRY` | `true` | Pass `--disable-telemetry` to `agy acp` |
| `ARA_MCP_WORKBENCH_DATABASE` | `.ara-workbench.db` | SQLite path for the `ara-mcp-workbench` reference MCP server |

## Reference FastMCP 4 Server & MCP 2.0 Extension Shims

[ara-mcp/src/ara/mcp/workbench.py](ara-mcp/src/ara/mcp/workbench.py) is a pure, standalone **FastMCP 4 / MCP 2.0 (`2026-07-28`)** reference server ("Ara Workbench") with zero `ara-core` dependency and zero Ara-specific shims—it works identically with `fastmcp.Client`, plain `pydantic-ai` (`MCPToolset`), Claude Code, or Cursor:

- **Typed Pydantic v2 `BaseModel` I/O & `outputSchema`** → automatically feeds Pydantic AI's `IncludeToolReturnSchemas` and `CodeMode` (`run_code`).
- **Explicit MCP `ToolAnnotations`** (`readOnlyHint`, `idempotentHint`, `destructiveHint`) → `readOnlyHint=True` automatically unlocks `CodeMode(speculate: declared)` without manual `SetToolMetadata` rules.
- **Tasks (`io.modelcontextprotocol/tasks`, SEP-2663) + Events (`io.modelcontextprotocol/events`, SEP-3415)** → `run_job` runs as a durable background task (`task=True`) and emits a typed `job.completed` event on finish/failure so subscribed hosts wake up over push with **zero polling**.
- **Interactive Elicitation (`ctx.elicit`), MCP Skills (`io.modelcontextprotocol/skills` via `SkillCatalogProvider`), Resources/Templates (`workbench://stats`, `workbench://notes/{note_id}`), and Prompts (`triage_notes`)**, backed by lifespan-managed SQLite.

```bash
# Run over stdio
uv run ara-mcp-workbench

# Or run over Streamable HTTP (for `MCP(url=...)` in YAML or remote clients)
uv run ara-mcp-workbench --transport http --host 127.0.0.1 --port 8765
```

To light up MCP 2.0 extensions that upstream `pydantic-ai` / `pydantic-ai-harness` do not wire natively yet, Ara quarantines four single-purpose shims under [ara-core/src/ara/_shims/mcp/](ara-core/src/ara/_shims/mcp/):

- [events.py](ara-core/src/ara/_shims/mcp/events.py) — `MCPEventSubscriber` (SEP-3415 push listener) + `MCPTaskEventBridge` supporting both **zero-poll `wait`** (via `pydantic_ai.external_events`) and **non-blocking `fire_and_wake`**.
- [elicitation.py](ara-core/src/ara/_shims/mcp/elicitation.py) — `make_ask_user_elicitation_handler()` bridging `ctx.elicit()` to Harness `AskUser` answerers.
- [skills.py](ara-core/src/ara/_shims/mcp/skills.py) — `MCPSkillsCapability` discovering `io.modelcontextprotocol/skills` as deferred `read_only` tools.
- [resources_prompts.py](ara-core/src/ara/_shims/mcp/resources_prompts.py) — `MCPResourcesAndPromptsCapability` exposing MCP resources, URI templates, and prompts as `read_only` tools for `CodeMode`.

## Workspace Layout

Ara is organized as a virtual `uv` workspace with four peer components sharing the `ara.*` namespace:

| Component | Purpose |
|---|---|
| `ara-core/` | UI-framework-free AG-UI 1.0 + A2UI v1.0 runtime, HTTP SSE server, multi-project hub, CLI, YAML agents, providers, extensions, and quarantined `_shims/`. |
| `ara-tui/` | Pi-inspired Textual AG-UI 1.0 terminal client (in-process or `--url`). |
| `ara-web/` | Svelte 5 + Vite + TypeScript AG-UI 1.0 + A2UI web client (built to `ara-web/dist/`). |
| `ara-mcp/` | Standalone FastMCP 4 (MCP 2.0) reference server (`ara-mcp-workbench`, zero `ara-core` dependencies). |

Supporting directories: `benchmarks/` (offline regression suite), `verification/` (TLA+ / TLC models & sync checker), and `docs/` ([extensions.md](docs/extensions.md), [performance.md](docs/performance.md)). See [AGENTS.md](AGENTS.md) for the detailed module map, invariants, and contributor guardrails.
