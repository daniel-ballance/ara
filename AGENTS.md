# AGENTS.md

Guidance for coding agents working in this repository (`ara`).

## Overview

Ara is a minimal, YAML-driven Pydantic AI agent project launched with Pydantic Pax.
It prioritizes small, readable, well-commented modules that serve as a reference for the Pydantic toolchain (`pydantic`, `pydantic-settings`, `pydantic-ai`, `pydantic-ai-harness`, `pydantic-ai-pax`, `fastmcp`).

## Tech Stack & Environment

- **Python 3.15+** — PEP 810 `lazy import` / `lazy from ... import ...` is enabled and used to keep CLI startup fast and optional provider extras isolated.
- **Package manager / build backend:** `uv` + `uv_build` (`src/` layout).
- **CLI:** `typer` + `rich` (`ara = "ara.cli:app"`, `ara-mcp-workbench = "ara.mcp.workbench:main"` in `pyproject.toml`).
- **Config:** `pydantic-settings` in `src/ara/settings.py` (never scatter raw `os.getenv("ARA_...")` calls).
- **Optional dependencies:** Provider- and MCP-extension-specific packages belong in `[project.optional-dependencies]` (`chatgpt`, `x`, `claude`, `google-ai`, `mcp`, `all`), not in core `dependencies`.

## Repository Layout

- `src/ara/agents/ara.yaml` — Declarative agent spec (`FileSystem`, `Shell`, `CodeMode`, `FallbackCompaction`, `RepoContext`, `Skills`, etc.).
- `src/ara/main.py` — Dynamic YAML loader (`load_agent`) resolving Harness capabilities on demand from `AgentSpec` via `ara._shims.main`. Exposes module-level `agent` for `pax --agent ara.main:agent`.
- `src/ara/settings.py` — Typed `AraSettings` and per-provider settings (`ChatGPTProviderSettings`, `XProviderSettings`, `ClaudeProviderSettings`, `GoogleAIProviderSettings`) via `pydantic-settings` with layered TOML config (`~/.config/ara/config.toml` + `.ara.toml`), `.env`, and env vars.
- `src/ara/cli.py` — Typer + Rich CLI (`ara`, `ara list`, `ara providers`, `ara login`, `ara --web-remote`) forwarding all Pax native flags and subcommands (`config`, `plugins`, `sessions`, `update`, `--version`, `--pax-help`, `-p`, `-c`, `--resume`, `-w`).
- `src/ara/mcp/` — Pure, portable FastMCP 4 (MCP 2.0 `2026-07-28`) reference servers with **zero Ara shims**:
  - `workbench.py` — SQLite-backed workspace notes & durable background job server (`ara-mcp-workbench`, stdio + Streamable HTTP) demonstrating typed Pydantic `outputSchema`, `ToolAnnotations`, `TasksExtension` (SEP-2663) + `EventsExtension` (SEP-3415 push completion), `ctx.elicit()`, `SkillCatalogProvider` (`io.modelcontextprotocol/skills`), resources/templates, and prompts.
- `src/ara/_shims/` — Quarantined compatibility shims isolated one module per upstream gap so they can be audited or deleted (`git rm`) when upstream catches up:
  - `main/` — Harness/Core YAML-spec adapters (`_artifact_scanner.py`, `_models.py`, `_spec.py`, `cdp_browser.py`, `compact_on_request.py`, `conversation_search.py`, `dynamic_workflow.py`, `fallback_compaction.py`, `memory.py`, `model_spec.py`, `repair_tool_arguments.py`, `skills.py`, `sub_agents.py`) behind `resolve_capability_type()` and `build_agent_from_spec()`.
  - `cli/` — Pax/Click integration shims (`_session.py`, `passthrough.py` `PaxPassthroughGroup` + `PaxSessionOptions`, `interactive.py` direct `chat()`, `web_remote.py` `_serve_web` + host probe).
  - `mcp/` — MCP 2.0 client/host shims (`events.py` SEP-3415 push subscriber + zero-poll `MCPTaskEventBridge` in `wait` & `fire_and_wake` modes, `elicitation.py` `ctx.elicit` -> `AskUser`, `skills.py` `MCPSkillsCapability`, `resources_prompts.py` `MCPResourcesAndPromptsCapability`, `plugin.py` `AraMCPExtensionsPlugin` registered as `mcp_extensions`).
- `src/ara/plugins/`
  - `providers.py` — Pax `Plugin` (`AraProvidersPlugin`) registering `ModelProvider`, `PluginLogin`, and `/sync-models` for installed Ara providers.
  - `pax.py` — Layered Pax host-plugin resolution (`build_ara_pax_plugins()`: YAML `metadata.pax_plugins` > `AraSettings.pax_plugins` > defaults; knows `mcp_extensions` -> `ara._shims.mcp.plugin:AraMCPExtensionsPlugin`).
- `src/ara/providers/`
  - `__init__.py` — Lazy provider registry (`resolve_model`, `check_provider_status`, `signed_in_providers`, `login_provider`), `genai-prices` `lookup_context_window()`, `discover_provider_models()`, `default_settings_for_model()`, `sync_models_to_pax()`, `ensure_initial_models_synced()`, `replace_codex_models_in_pax()`.
  - `_common.py` — Shared stdlib + core `pydantic_ai` helpers (`ToolResultPayload`, `serialize_tool_return()`, message/history flattening for stateful agentic backends) with zero optional-extra imports.
  - `_http.py` — Shared `httpx2` client factory (`create_async_http_client`, `managed_async_http_client`) imported lazily by HTTP-backed providers.
  - `_storage.py` — `JsonCredentialStore` (OS keyring with `0600` JSON fallback under `~/.config/ara/`, backed by `pydantic` `TypeAdapter` / `pydantic_core`).
  - `_mcp_bridge.py` — Reusable in-process localhost FastMCP Streamable HTTP bridge with per-session Bearer auth and queue-suspended `asyncio.Future` tool handoff.
  - `chatgpt/` — `OpenAICodexProvider` / `OpenAICodexModel` branded as `chatgpt:` (falls back to Pax's `openai-codex` credentials).
  - `x/` — RFC 8628 Device Code OAuth (`auth.x.ai`) + `OAuthCredentialsProvider` + `OpenAIResponsesModel` (`api.x.ai/v1`).
  - `claude/` — `claude-agent-sdk` driving stripped-down Claude Code (`tools=[]`, `setting_sources=[]`, `strict_mcp_config=True`) over `FastMCPToolBridge`.
  - `google_ai/` — `agent-client-protocol` driving stripped-down `agy acp --stdio --include-default-customizations=false` over `FastMCPToolBridge`.

## Important Invariants

1. **Never execute runs at import time:** `src/ara/main.py` is imported by Pax (`--agent ara.main:agent`). Keep module-level code limited to constructing `agent`.
2. **Keep subscription and API-key providers strictly separated:**
   - Custom provider `name` / `Model.system` must remain `chatgpt`, `x`, `claude`, `google-ai` so telemetry/reporting never mixes with `openai`, `xai`, `anthropic`, `google`.
   - `claude` unconditionally masks `ANTHROPIC_API_KEY=""` and `ANTHROPIC_AUTH_TOKEN=""` via `sdk_env()` (because `claude-agent-sdk` merges `options.env` on top of `os.environ`); `google-ai` unconditionally strips `GEMINI_API_KEY`/`GOOGLE_API_KEY` from `agy acp` subprocesses. Neither touches the parent process env, so `anthropic:`, `google:`, `openai:`, and `xai:` still read API keys normally.
   - Always resolve `context_window` via `lookup_context_window()` in custom provider `model_profile()` methods so Pax's status bar and compaction thresholds know exact limits.
3. **Never double-wrap Code Mode or collide tools with Pax:**
   - When launching Pax via `chat()` or `_serve_web()`, set `run.code_mode=False` and `run.speculative_code_mode=False`, and build `builtin_plugins` via `build_ara_pax_plugins()` (precedence: YAML `metadata.pax_plugins` > `AraSettings.pax_plugins` via env/`.env`/`.ara.toml`/`~/.config/ara/config.toml` > defaults `persistence`, `mcp`, `hooks`, `notifications`, `ask_user`, always plus `ara_providers` and `web` for `--web-remote`)—omitting Pax's `coder`, `repo_context`, `compaction`, `refinement`, and `observability` plugins unless explicitly opted in.
4. **Preserve Code Mode tool contracts in YAML:**
   - `Shell.default_timeout` must stay `<= 270` (hard limit of the persistent `shell` tool).
   - `SetToolMetadata(tools=["shell"], fold_into_code_mode=True)` folds `shell` into `run_code`.
   - Only tag side-effect-free tools (`read_file`, `list_files`, `grep`, `file_info`, etc.) as `read_only: true` for `speculate: declared`; never tag mutating or costly tools (`shell`, `write_file`, `edit_file`, `create_directory`, `delegate_task`, `browser_cdp`, `advisor`).
   - Do not tag core tools with `searchable: true` or `ToolSearch` will hide them at session start.
   - Do not add `DeduplicateFileReads` while `CodeMode(tools: all)` is active: it inspects top-level `ToolCallPart`s in message history (`run_code`), so it cannot deduplicate `read_file` calls executed inside the Monty sandbox.
5. **Preserve queue-suspended tool ownership in `FastMCPToolBridge`:**
   - Never execute Ara tools inside Claude Code or Antigravity directly; always yield `ToolCallPart` back to Pydantic AI and resume the suspended FastMCP handler when Pydantic AI returns `ToolReturnPart`.
6. **Keep provider & MCP extras lazy & optional:**
   - Never import `claude_agent_sdk`, `acp`, `fastmcp`, `fastmcp_tasks`, or `fastmcp_events` at top level in `cli.py`, `main.py`, `_shims/__init__.py`, `_shims/mcp/__init__.py`, `mcp/__init__.py`, `providers/__init__.py`, `providers/_common.py`, or `plugins/providers.py`. Guard optional imports cleanly with helpful `uv sync --extra <name>` errors.
7. **Sanctioned protocols only:**
   - Never spoof client identity/fingerprint headers to bypass server-side checks.
8. **Quarantine and tag shims consistently (and keep MCP servers shim-free):**
   - Place standalone Harness/Pax/Click/MCP compatibility adapters in `src/ara/_shims/main/`, `src/ara/_shims/cli/`, or `src/ara/_shims/mcp/` (one module per upstream gap).
   - Keep MCP servers in `src/ara/mcp/` 100% pure, portable MCP 2.0 / FastMCP 4 with zero Ara shims; all client/host extension bridges live in `src/ara/_shims/mcp/`.
   - Keep small, provider-local workarounds co-located with their provider and tag every shim (in `_shims/` or co-located) with `SHIM(<upstream>):` + `Remove when:` so `rg "SHIM\(" src/` always gives a live index during dependency upgrades.
9. **Library standardization:**
   - **CLI:** `typer` + `rich` (no `argparse`; don't use `pydantic-settings`'s `CliApp`).
   - **HTTP:** `httpx2` via `ara.providers._http` (never legacy `httpx`, `requests`, `urllib`, or `aiohttp` in Ara code).
   - **Config & env vars:** `pydantic-settings` in `src/ara/settings.py` (layered `~/.config/ara/config.toml` + `.ara.toml` + `.env` + env vars; never scatter raw `os.getenv`).
   - **Data / JSON:** `pydantic` (`BaseModel` / `TypeAdapter` / `pydantic_core`) over `dataclasses.asdict` + stdlib `json`.

## Capability Composition & Tradeoffs

`src/ara/agents/ara.yaml` is intentionally a kitchen-sink experimental spec exercising the Pydantic AI / Harness surface. When building focused or production specs under `src/ara/agents/`, pick a deliberate subset—several capabilities overlap, duplicate work, or pull in opposite directions:

- **Unrestricted `Shell` vs. scoped read tools & scanners:**
  - Read tools over distinct stores (`read_memory`, `read_plan`, `search_conversation_history`, `read_tool_result`) are naturally separated by backing store, while overlapping file readers (`read_file` vs. `read_skill_file` vs. `shell`) rely only on soft prompt/tool guidance.
  - An unrestricted local `Shell(denied_commands=[])` can bypass `read_file`, `read_skill_file`'s `ArtifactScanner`, `ReportStaleFiles`, and `FileSystem`'s `read_only_patterns`. `PromptInjectionDefender` still screens `shell` stdout (runs `innermost`) and Pax `/permissions` gates commands interactively, but **hard read-only enforcement requires omitting `Shell` (or sandboxing it)**—e.g. `read_only: true` sub-agents wrapped in `ReadOnlyWorkspace`, or `BubblewrappedWorkspace` / `DockerContainer`.
- **`CodeMode` boundaries (`DeduplicateFileReads`, `BackgroundTools`, inner hooks):**
  - `CodeMode` sits `outermost`: inner tool hooks (`PromptInjectionDefender`, `RequireVerification`, `ToolOutputLimits`, `ReportStaleFiles`) *do* observe calls made inside `run_code`.
  - History-scanning capabilities like `DeduplicateFileReads` only see top-level `ToolCallPart`s (`run_code`), so they cannot deduplicate nested `read_file` calls.
  - `BackgroundTools` deliberately skips calls dispatched inside `run_code` and `sequential=True` tools (`run_code`, `run_workflow`), and cancels in-flight tasks when a run ends. Use `Shell`'s native `await shell(command=..., mode="background")` for long-running processes that should outlive a turn (dev servers, watchers, builds), and `BackgroundTools` for non-sandboxed, non-sequential top-level tools (`advisor`, external/MCP tools).
- **Orchestration overlap (`SubAgents` vs. `DynamicWorkflow` vs. `Advisor`):**
  - `SubAgents(task_control=True)` fits interactive/open-ended delegation (background tasks, steering, `ask_parent`, disk-defined `agent_folders`).
  - `DynamicWorkflow` fits programmatic fan-out/pipelines/voting in a single Python turn over fixed specialist roles.
  - `Advisor` fits quick second-opinion consultations without delegating workspace control. Focused agents usually choose one primary delegation pattern rather than carrying all three in context.
- **Persistence overlap (Pax `--resume` vs. `StepPersistence` + `ConversationSearch`):**
  - Pax's `persistence` plugin (`pydantic_ai_pax.runtime.sessions`, enabled in both interactive and `--web-remote` via `build_ara_pax_plugins()`) runs its own `StepPersistence(capture_frontier=True)` into Pax's central `SqliteSessionStore` (powering `-c`, `--resume`, `/resume`).
  - `ara.yaml`'s `StepPersistence(database: .agent-steps.db)` writes to a separate workspace-local SQLite DB to feed `ConversationSearch` (`SnapshotHistorySource`) and provide standalone/headless durability outside Pax. Using both double-writes step snapshots; Pax-only agents can omit local `StepPersistence` unless they need `ConversationSearch` or non-Pax runs.
- **Deferred capabilities & toolset lifecycles (`CDPBrowser`, `IncludeToolReturnSchemas`):**
  - `defer_loading: true` hides a capability's tools behind `load_capability` (zero turn-0 prompt overhead), **not** its toolset's `__aenter__` hook—which is why `_shims/main/cdp_browser.py` defers Chrome startup until the first `browser_cdp` call.
  - `IncludeToolReturnSchemas(tools="all")` emits warnings on top-level text/dynamic tools (`advisor`, `run_workflow`) unless they explicitly set `include_return_schema=False`.

## Verification Commands

```bash
# Install / sync all provider extras + dev tools (pytest)
uv sync --extra all

# Run fast offline test suite (settings, CLI/plugins, providers, ara.yaml end-to-end)
uv run pytest

# CLI & provider smoke checks
uv run ara --help
uv run ara list
uv run ara providers
uv run ara --version
uv run pax --version
uv run ara-mcp-workbench --help

# Sync models & default settings into Pax's /model menu
uv run ara providers --sync

# Audit all quarantined and co-located upstream shims
rg "SHIM\(" src/
```
