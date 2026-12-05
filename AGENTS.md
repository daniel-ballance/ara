# AGENTS.md

Guidance for coding agents working in this repository (`ara`).

## Overview

Ara is a minimal, YAML-driven Pydantic AI agent project organized as a flat polyglot monorepo around a virtual `uv` workspace root (`pyproject.toml`, not a Python package itself) and four peer top-level components:
- **`ara-core` (`ara-core/`)** — UI-framework-free Pydantic AI + Harness runtime speaking **AG-UI 1.0** + **A2UI** custom events (`ara serve`, `ara run`, CLI, providers, agents, shims), with portable Core Extensions (`.ara/plugins/`, `.ara/prompts/`, `ara.plugins` entry points), user-level `uv` overlay packages (`ara pkg`), operator workspace trust (`ara trust`), unified TOML themes (`.ara/themes/*.toml`), and **no `textual` dependency**.
- **`ara-tui` (`ara-tui/`)** — Pi-inspired **Textual** TUI client speaking AG-UI 1.0 (in-process or via `--url`), with unified `.ara/themes/*.toml` palettes and separate interface-only TUI Customizations (`.ara/tui/` renderers, styles, keybindings, plus legacy `.ara/tui/themes/*.toml` fallback).
- **`ara-web` (`ara-web/`)** — Svelte 5 + Vite + TypeScript AG-UI 1.0 + A2UI web client built to `ara-web/dist/` and served automatically at `/` by `ara serve` (with desktop sidebar, mobile native `<dialog>` drawer, T3 Code-style thread lifecycle (Working / Done / Failed row status with live run timers, Inbox or Project-folder layouts, Pinned, Working, Snoozed and Settled sections, swipe-to-triage on touch; rules in `ara-web/src/lib/threadLifecycle.ts`), live streaming markdown, collapsible tool diffs, A2UI surfaces, Approvals/`AskUser`, Bearer token auth, unified TOML themes, and trust-gated `.ara/web/` CSS/ESM customizations).
- **`ara-mcp` (`ara-mcp/`)** — Pure, portable FastMCP 4 (MCP 2.0 `2026-07-28`) reference servers with **zero `ara-core` dependency and zero Ara shims**.

The three Python workspace members share the PEP 420 `ara.*` import namespace (`ara.core`, `ara.tui`, `ara.mcp`) via `uv_build` (`namespace = true`), keeping every component's dependencies isolated while preserving clean `ara.*` imports.

It prioritizes small, readable, well-commented modules serving as a reference for the Pydantic toolchain (`pydantic`, `pydantic-settings`, `pydantic-ai`, `pydantic-ai-harness`, `fastmcp`, `ag-ui-protocol`).

## Tech Stack & Environment

- **Python 3.15+** — PEP 810 `lazy import` / `lazy from ... import ...` is enabled and used to keep CLI startup fast and optional provider extras isolated.
- **Package manager / build backend:** Virtual `uv` workspace at repo root + `uv_build` (`namespace = true`, `src/` layout) per Python package (`ara-core`, `ara-tui`, `ara-mcp`).
- **CLI:** `typer` + `rich` (`ara = "ara.cli:app"` in `ara-core/pyproject.toml`, `ara-mcp-workbench = "ara.mcp.workbench:main"` in `ara-mcp/pyproject.toml`).
- **Config:** `pydantic-settings` in `ara-core/src/ara/settings.py` (never scatter raw `os.getenv("ARA_...")` calls).
- **Optional dependencies:** Provider-, MCP-, and telemetry-specific packages belong in `[project.optional-dependencies]` of `ara-core/pyproject.toml` (`chatgpt`, `x`, `claude`, `google-ai`, `mcp`, `telemetry`, `all`), not in core `dependencies`.

## Repository Layout

- `pyproject.toml` — Virtual `uv` workspace root (`members = ["ara-core", "ara-tui", "ara-mcp"]`), dev `pytest` group, and unified `testpaths`.
- `ara-core/` — UI-framework-free Python runtime, server, CLI, providers, agents, shims, and tests (`ara-core/tests/`):
  - `ara-core/src/ara/agents/` — Declarative YAML specs:
    - `ara.yaml` — Kitchen-sink experimental agent (`FileSystem`, `Shell`, `CodeMode`, `FallbackCompaction`, `RepoContext`, `Skills`, `SubAgents`, `DynamicWorkflow`, etc.).
    - `py.yaml` — Minimal Pi-inspired coding agent (`read_file`, `write_file`, `edit_file`, `shell` via `CodeMode`).
    - `review.yaml` — Strict hard read-only code review agent (omits `Shell`, `FileSystem(read_only=True)`).
  - `ara-core/src/ara/main.py` — Dynamic YAML loader (`load_agent`) resolving Harness capabilities on demand from `AgentSpec` via `ara._shims.main`.
  - `ara-core/src/ara/settings.py` — Typed `AraSettings`, `ServerSettings`, `TuiSettings`, `TelemetrySettings`, and per-provider settings (`ChatGPTProviderSettings`, `XProviderSettings`, `ClaudeProviderSettings`, `GoogleAIProviderSettings`) via `pydantic-settings` with layered TOML config (`~/.config/ara/config.toml` + `.ara.toml`), `.env`, and env vars.
  - `ara-core/src/ara/telemetry.py` — UI-free unified structured JSONL logging (`0600` rotating, pre-fan-out secret redaction) and OpenTelemetry (+ Pydantic AI GenAI semconv v6) tracing, metrics, logs, and pure ASGI `OTelASGIMiddleware`.
  - `ara-core/src/ara/perf.py` and `perf_summary.py` — Leaf modules (never import `ara.core`) for local runtime timing, active-turn asyncio loop-lag & RSS sampling, and bounded rotated-log / live performance reports.
  - `ara-core/src/ara/client_perf.py` — Leaf module with strict v1 browser performance beacon schemas (`POST /telemetry/client`, `ara.web.turn` root spans). Enable collection with `ARA_OTEL_CLIENT_PERF=true`.
  - `ara-core/src/ara/trust.py`, `plugin_config.py`, `packages.py`, `themes.py` — Leaf modules (never import `pydantic_ai` or `textual`) for operator-owned workspace trust (`trusted_workspaces.json`), layered `[plugins.<name>]` TOML config, Ara's user-level `uv` overlay (`<config_dir>/overlay/`) + unified agent/resource discovery, and strictly validated flat TOML themes shared by TUI and Web.
  - `ara-core/src/ara/cli.py` — Typer + Rich CLI (`ara` / `ara tui`, `ara run`, `ara serve`, `ara pkg [install|remove|update|list|enable|disable|check]`, `ara trust [--revoke]`, `ara sessions [show|fork|delete]`, `ara logs`, `ara perf`, `ara eval`, `ara list`, `ara providers`, `ara login`).
  - `ara-core/src/ara/core/` — 100% UI-framework-free AG-UI 1.0 runtime (never imports `textual`):
    - `session.py` — `AraRuntime`, `AraAGUIAdapter`, `AraAGUIEventStream`, `build_resume_entries`, refcounted `request_reload()`, direct `dispatch_action()`, core `ara` extension (`/plugins`, `/perf`, `/trust`), and deferred `ara-extensions` capability.
    - `sessions.py` — Atomic JSONL session persistence (`SessionStore`, `SessionSummary` incl. thread lifecycle metadata: `settled`, `snoozed_until`, `last_visited_at`, `last_run_status` / `last_run_completed_at`; `sanitize_resumed_messages`, `fork`).
    - `headless.py` — UI-free streaming runner for `ara run` (plain text or `--json` AG-UI NDJSON).
    - `mcp_plugin.py` — Portable Core Extension (`AraMCPPlugin`) built on `Extension` + `@ext.lifespan` + `Host` + typed `ui.*` for `.mcp.json` / MCP 2.0 servers (`/mcp`).
    - `evals.py` — Isolated coding-agent evaluation harness (`ara eval`) + Arize Phoenix datasets/experiments/annotations publisher.
    - `server.py` — Starlette AG-UI 1.0 HTTP SSE server (`POST /ag-ui`, `POST /a2ui/action`, `GET /customizations`, `GET /ext/{asset_id}`, `GET /health`, `GET /debug/perf`, `POST /telemetry/client`, `GET /events`, `POST /ask-user/{id}`, `POST /commands`, `POST /reload`, `/sessions*`, `/threads*`, `/projects*`, `/p/{project_id}/*`, `/fs/dirs`, `/models`, `/model`, optional Bearer auth & CORS, `serve_agui`).
    - `assets.py` — Content-addressed, trust-gated Web CSS/ESM & theme asset index (`WebAssetIndex`).
    - `projects.py` — Persistent multi-project registry (`~/.config/ara/projects.json`, atomic `0600`) + built-in Scratch ("not a project") workspace (`~/.config/ara/scratch/`, `py.yaml`) + directory browser.
    - `hub.py` — Option B Multi-Project Hub (`ProjectHub`) serving the primary workspace in-process and lazily spawning isolated child `ara serve --no-web --no-hub` workers per registered project & Scratch, reverse-proxied SSE-safely at `/p/{project_id}/*` via `httpx2`.
    - `a2ui.py` — Official Google A2UI v1.0 (`a2ui-core` + `a2ui-agent-sdk` Basic Catalog v1.0) authoring builders (`ui.*`), canonical `createSurface`/`updateComponents`/`updateDataModel`/`deleteSurface` message builders & validators, `A2UIOperationsEvent` (`activity_type="a2ui-surface"`, `a2ui_operations`), `ActionEvent` (v1.0 `action`), `StatusChip` / `StatusChipsEvent`, and `A2UICapability` (`a2ui_create_surface`, `a2ui_update_components`, `a2ui_update_data_model`, `a2ui_delete_surface`, rejecting `:` on model surfaces).
    - `plugins.py` — Declarative Core Extension contract (`Extension`, `Host`, `LifespanHandle`, `PluginGeneration`, `SlashCommand`, `PromptTemplate`, `PluginRegistry` with Harness-aligned loose-file loading and refcounted hot-reload).
  - `ara-core/src/ara/_shims/` — Quarantined compatibility shims isolated one module per upstream gap so they can be audited or deleted (`git rm`) when upstream catches up:
    - `main/` — Harness/Core YAML-spec adapters (`_artifact_scanner.py`, `_models.py`, `_spec.py`, `cdp_browser.py`, `code_mode.py`, `compact_on_request.py`, `conversation_search.py`, `dynamic_workflow.py`, `fallback_compaction.py`, `memory.py`, `model_spec.py`, `repair_tool_arguments.py`, `skills.py`, `sub_agents.py`) behind `resolve_capability_type()` and `build_agent_from_spec()`.
    - `mcp/` — MCP 2.0 client/host shims (`events.py` SEP-3415 push subscriber + zero-poll `MCPTaskEventBridge` in `wait` & `fire_and_wake` modes, `elicitation.py` `ctx.elicit` -> `AskUser`, `skills.py` `MCPSkillsCapability`, `resources_prompts.py` `MCPResourcesAndPromptsCapability`).
  - `ara-core/src/ara/providers/`
    - `__init__.py` — Lazy provider registry (`resolve_model`, `discover_provider_models`, `check_provider_status`, `signed_in_providers`, `login_provider`), `genai-prices` `lookup_context_window()`.
    - `_common.py` — Shared stdlib + core `pydantic_ai` helpers (`ToolResultPayload`, `serialize_tool_return()`, message/history flattening for stateful agentic backends) with zero optional-extra imports.
    - `_http.py` — Shared `httpx2` client factory (`create_async_http_client`, `managed_async_http_client`) imported lazily by HTTP-backed providers.
    - `_storage.py` — `JsonCredentialStore` (OS keyring with `0600` JSON fallback under `~/.config/ara/`, backed by `pydantic` `TypeAdapter` / `pydantic_core`).
    - `_mcp_bridge.py` — Reusable in-process localhost FastMCP Streamable HTTP bridge with per-session Bearer auth and queue-suspended `asyncio.Future` tool handoff.
    - `chatgpt/` — `OpenAICodexProvider` / `OpenAICodexModel` branded as `chatgpt:` (falls back to `~/.codex/auth.json`).
    - `x/` — RFC 8628 Device Code OAuth (`auth.x.ai`) + `OAuthCredentialsProvider` + `OpenAIResponsesModel` (`api.x.ai/v1`).
    - `claude/` — `claude-agent-sdk` driving stripped-down Claude Code (`tools=[]`, `setting_sources=[]`, `strict_mcp_config=True`) over `FastMCPToolBridge`.
    - `google_ai/` — `agent-client-protocol` driving stripped-down `agy acp --stdio --include-default-customizations=false` over `FastMCPToolBridge`.
- `ara-tui/` — Pi-inspired Textual AG-UI 1.0 TUI client (`ara-tui/src/ara/tui/` + `ara-tui/tests/`):
  - `app.py`, `theme.tcss`, `models.py`, `state.py`, `transport.py`, `customizations.py`, and `widgets/{blocks,a2ui,composer,footer,interrupts,pickers}.py`.
- `ara-web/` — Svelte 5 + Vite + TypeScript AG-UI 1.0 + A2UI web client (`ara-web/src/`, built to `ara-web/dist/`).
- `ara-mcp/` — Pure, portable FastMCP 4 (MCP 2.0 `2026-07-28`) reference servers with **zero `ara-core` deps and zero Ara shims** (`ara-mcp/src/ara/mcp/` + `ara-mcp/tests/`):
  - `workbench.py` — SQLite-backed workspace notes & durable background job server (`ara-mcp-workbench`, stdio + Streamable HTTP) demonstrating typed Pydantic `outputSchema`, `ToolAnnotations`, `TasksExtension` (SEP-2663) + `EventsExtension` (SEP-3415 push completion), `ctx.elicit()`, `SkillCatalogProvider` (`io.modelcontextprotocol/skills`), resources/templates, and prompts.
- `benchmarks/run.py` — Offline cold-start, YAML, persistence, SSE, web rendering, and gzip benchmarks with JSON baseline comparison (dual gate: `>15%` AND `>5 ms` floor; `8 KiB` gzip bundle growth; `--skip-web` baselines compare only against `--skip-web` runs).
- `verification/` — Formal verification models & runner (`verification/run-tla.sh` pinned to TLC 2.19 / `tla2tools.jar` `v1.7.4`, with TLA+ specs for `ProjectHub` worker lifecycle, `FastMCPToolBridge` tool handoff, and `ExtensionReload` generation refcounting/shutdown; paired with Hypothesis/`fast-check` property suites and `.agents/skills/formal-verify-*` skills).
- `docs/extensions.md` — Authoring guide for Core Extensions (`Extension`, `Host`, typed `ui.*`), `uv` overlay packages (`ara pkg`), workspace trust (`ara trust`), unified TOML themes, and TUI/Web customizations.
- `docs/performance.md` & `.agents/skills/ara-performance/SKILL.md` — End-to-end performance monitoring guide (Phoenix traces, `ARA_OTEL_PERF_LOCAL`, `ARA_OTEL_CLIENT_PERF`, `ara perf`, `/perf`, `GET /debug/perf`, `ara eval` perf metrics, and offline benchmark workflow).

## Important Invariants

1. **Keep `ara-core` UI-framework-free:** Never add `textual` to `ara-core/pyproject.toml` or import `textual` (or any UI toolkit) from `ara-core/src/ara/core/`. All runtime ↔ UI communication goes over AG-UI 1.0 events (`ara.core.session` / `ara.core.a2ui` / `ara.core.server`).
2. **Keep subscription and API-key providers strictly separated:**
   - Custom provider `name` / `Model.system` must remain `chatgpt`, `x`, `claude`, `google-ai` so telemetry/reporting never mixes with `openai`, `xai`, `anthropic`, `google`.
   - `claude` unconditionally masks `ANTHROPIC_API_KEY=""` and `ANTHROPIC_AUTH_TOKEN=""` via `sdk_env()` (because `claude-agent-sdk` merges `options.env` on top of `os.environ`); `google-ai` unconditionally strips `GEMINI_API_KEY`/`GOOGLE_API_KEY` from `agy acp` subprocesses. Neither touches the parent process env, so `anthropic:`, `google:`, `openai:`, and `xai:` still read API keys normally.
   - Always resolve `context_window` via `lookup_context_window()` in custom provider `model_profile()` methods so Ara's status footer and compaction thresholds know exact limits.
3. **Preserve Code Mode tool contracts in YAML:**
   - `Shell.default_timeout` must stay `<= 270` (hard limit of the persistent `shell` tool).
   - `SetToolMetadata(tools=["shell"], fold_into_code_mode=True)` folds `shell` into `run_code`.
   - Only tag side-effect-free tools (`read_file`, `list_files`, `grep`, `file_info`, etc.) as `read_only: true` for `speculate: declared`; never tag mutating or costly tools (`shell`, `write_file`, `edit_file`, `create_directory`, `delegate_task`, `browser_cdp`, `advisor`).
   - Do not tag core tools with `searchable: true` or `ToolSearch` will hide them at session start.
   - Do not add `DeduplicateFileReads` while `CodeMode(tools: all)` is active: it inspects top-level `ToolCallPart`s in message history (`run_code`), so it cannot deduplicate `read_file` calls executed inside the Monty sandbox.
4. **Preserve queue-suspended tool ownership in `FastMCPToolBridge`:**
   - Never execute Ara tools inside Claude Code or Antigravity directly; always yield `ToolCallPart` back to Pydantic AI and resume the suspended FastMCP handler when Pydantic AI returns `ToolReturnPart`.
5. **Keep CLI startup fast & provider/MCP extras lazy:**
   - Never import `pydantic_ai`, `textual`, `ag_ui`, `a2ui`, `starlette`, `uvicorn`, `httpx2`, `opentelemetry`, `claude_agent_sdk`, `acp`, `fastmcp`, `fastmcp_tasks`, or `fastmcp_events` eagerly in `cli.py`, `settings.py`, `telemetry.py`, `perf.py`, `perf_summary.py`, `client_perf.py`, `trust.py`, `plugin_config.py`, `packages.py`, `themes.py`, `_shims/__init__.py`, `_shims/mcp/__init__.py`, `mcp/__init__.py`, `providers/__init__.py`, or `providers/_common.py`. Also keep `perf.py`, `perf_summary.py`, `client_perf.py`, `trust.py`, `plugin_config.py`, `packages.py`, and `themes.py` outside `ara.core` (since `ara/core/__init__.py` eagerly loads `a2ui` and `plugins`). Guard optional imports cleanly with helpful `uv sync --extra <name>` errors.
6. **Sanctioned protocols only:**
   - Never spoof client identity/fingerprint headers to bypass server-side checks.
7. **Quarantine and tag shims consistently (and keep MCP servers shim-free):**
   - Place standalone Harness/Core/MCP compatibility adapters in `ara-core/src/ara/_shims/main/` or `ara-core/src/ara/_shims/mcp/` (one module per upstream gap).
   - Keep MCP servers in `ara-mcp/src/ara/mcp/` 100% pure, portable MCP 2.0 / FastMCP 4 with zero `ara-core` deps or Ara shims; all client/host extension bridges live in `ara-core/src/ara/_shims/mcp/`.
   - Keep small, provider-local workarounds co-located with their provider and tag every shim (in `_shims/` or co-located) with `SHIM(<upstream>):` + `Remove when:` so `rg "SHIM\(" ara-core/src/ ara-tui/src/ ara-mcp/src/` always gives a live index during dependency upgrades.
8. **Library standardization:**
   - **CLI:** `typer` + `rich` (no `argparse`; don't use `pydantic-settings`'s `CliApp`).
   - **HTTP:** `httpx2` via `ara.providers._http` (never legacy `httpx`, `requests`, `urllib`, or `aiohttp` in Ara code).
   - **Config & env vars:** `pydantic-settings` in `ara-core/src/ara/settings.py` (layered `~/.config/ara/config.toml` + `.ara.toml` + `.env` + env vars; never scatter raw `os.getenv`).
   - **Data / JSON:** `pydantic` (`BaseModel` / `TypeAdapter` / `pydantic_core`) over `dataclasses.asdict` + stdlib `json`.

## Capability Composition & Tradeoffs

`ara-core/src/ara/agents/ara.yaml` is intentionally a kitchen-sink experimental spec exercising the Pydantic AI / Harness surface, while `ara-core/src/ara/agents/py.yaml` is a minimal Pi-inspired spec. When building focused specs under `ara-core/src/ara/agents/`, pick a deliberate subset:

- **Unrestricted `Shell` vs. scoped read tools & scanners:**
  - Read tools over distinct stores (`read_memory`, `read_plan`, `search_conversation_history`, `read_tool_result`) are naturally separated by backing store, while overlapping file readers (`read_file` vs. `read_skill_file` vs. `shell`) rely only on soft prompt/tool guidance.
  - An unrestricted local `Shell(denied_commands=[])` can bypass `read_file`, `read_skill_file`'s `ArtifactScanner`, `ReportStaleFiles`, and `FileSystem`'s `read_only_patterns`. `PromptInjectionDefender` still screens `shell` stdout (runs `innermost`) and Ara's `--permission-mode` gates commands interactively, but **hard read-only enforcement requires omitting `Shell` (or sandboxing it)**—e.g. `read_only: true` sub-agents wrapped in `ReadOnlyWorkspace`, or `BubblewrappedWorkspace` / `DockerContainer`.
- **`CodeMode` boundaries (`DeduplicateFileReads`, `BackgroundTools`, inner hooks):**
  - `CodeMode` sits `outermost`: inner tool hooks (`PromptInjectionDefender`, `RequireVerification`, `ToolOutputLimits`, `ReportStaleFiles`) *do* observe calls made inside `run_code`.
  - History-scanning capabilities like `DeduplicateFileReads` only see top-level `ToolCallPart`s (`run_code`), so they cannot deduplicate nested `read_file` calls.
  - `BackgroundTools` deliberately skips calls dispatched inside `run_code` and `sequential=True` tools (`run_code`, `run_workflow`), and cancels in-flight tasks when a run ends. Use `Shell`'s native `await shell(command=..., mode="background")` for long-running processes that should outlive a turn (dev servers, watchers, builds), and `BackgroundTools` for non-sandboxed, non-sequential top-level tools (`advisor`, external/MCP tools).
- **Orchestration overlap (`SubAgents` vs. `DynamicWorkflow` vs. `Advisor`):**
  - `SubAgents(task_control=True)` fits interactive/open-ended delegation (background tasks, steering, `ask_parent`, disk-defined `agent_folders`).
  - `DynamicWorkflow` fits programmatic fan-out/pipelines/voting in a single Python turn over fixed specialist roles.
  - `Advisor` fits quick second-opinion consultations without delegating workspace control. Focused agents usually choose one primary delegation pattern rather than carrying all three in context.
- **Deferred capabilities & toolset lifecycles (`CDPBrowser`, `IncludeToolReturnSchemas`):**
  - `defer_loading: true` hides a capability's tools behind `load_capability` (zero turn-0 prompt overhead), **not** its toolset's `__aenter__` hook—which is why `_shims/main/cdp_browser.py` defers Chrome startup until the first `browser_cdp` call.
  - `IncludeToolReturnSchemas(tools="all")` emits warnings on top-level text/dynamic tools (`advisor`, `run_workflow`) unless they explicitly set `include_return_schema=False`.

## Local Deployment (`ara-web.service`)

- Keep `ara-web.service` (`~/.config/systemd/user/ara-web.service`, bound to `127.0.0.1:8000` and exposed on Tailscale Serve HTTPS `:443`) as the **single persistent service** for running Ara Web on this machine.
- Do **not** create extra long-lived `ara serve` systemd services or additional Tailscale Serve ports for feature work (ephemeral local servers used during isolated testing/QA should be stopped when done).
- **Default end-to-end delivery loop:** Unless the user asks for a draft/PR-only change or explicitly says not to ship, complete the whole pipeline after verifying edits:
  1. Commit verified changes on the working branch.
  2. Merge / fast-forward into `main` and push to `origin/main`.
  3. Sync the local primary `main` checkout (where `ara-web.service` runs, e.g. `/home/danballance/Code/ara`) with `origin/main`.
  4. Sync Python/Web deps if lockfiles changed, rebuild `ara-web/dist` if `ara-web/` changed, restart `ara-web.service` in place, and verify `systemctl --user is-active ara-web.service` + `curl -fsS http://127.0.0.1:8000/health`:

```bash
# In the primary main checkout (e.g. /home/danballance/Code/ara)
git fetch origin && git merge --ff-only origin/main

# Sync Python deps if pyproject.toml / uv.lock changed
uv sync --extra all

# Rebuild ara-web/dist if ara-web/ changed
npm --prefix ara-web run build

# Replace the running instance in place and verify health
systemctl --user restart ara-web.service
systemctl --user is-active ara-web.service
curl -fsS http://127.0.0.1:8000/health
```

## Verification Commands

```bash
# Install / sync all provider extras + dev tools (pytest)
uv sync --extra all

# Run fast offline test suite (settings, CLI, core/TUI, extensions, MCP, providers, YAML specs, Hypothesis properties)
uv run pytest

# Run the 5-stage automated polish gate: Deps/Vulns/Shims -> Code Tests -> Formal Verification -> UI Browser Gate -> Performance
./scripts/polish-gate.sh
./scripts/polish-gate.sh --compare-t3 --fail-on-vulns  # also compare vs live T3 Code Web & fail on vulnerabilities

# Check formal verification sync drift & run TLA+ models (ProjectHub, FastMCPToolBridge, ExtensionReload)
./verification/check-sync.sh
./verification/run-tla.sh

# CLI & provider smoke checks
uv run ara --help
uv run ara list
uv run ara providers
uv run ara perf --help
uv run ara serve --help
uv run ara-mcp-workbench --help

# Run the offline benchmark suite and compare a subsequent run
uv run --offline --no-sync python benchmarks/run.py --output /tmp/ara-bench.json
uv run --offline --no-sync python benchmarks/run.py --compare /tmp/ara-bench.json --fail-on-regression

# Audit all quarantined and co-located upstream shims
rg "SHIM\(" ara-core/src/ ara-tui/src/ ara-mcp/src/
```
