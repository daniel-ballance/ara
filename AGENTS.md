# AGENTS.md

Guidance for coding agents working in this repository (`ara`).

## Overview

Ara is a minimal, YAML-driven Pydantic AI agent project launched with Pydantic Pax.
It prioritizes small, readable, well-commented modules that serve as a reference for the Pydantic toolchain (`pydantic`, `pydantic-settings`, `pydantic-ai`, `pydantic-ai-harness`, `pydantic-ai-pax`, `fastmcp`).

## Tech Stack & Environment

- **Python 3.15+** — PEP 810 `lazy import` / `lazy from ... import ...` is enabled and used to keep CLI startup fast and optional provider extras isolated.
- **Package manager / build backend:** `uv` + `uv_build` (`src/` layout).
- **CLI:** `typer` + `rich` (`ara = "ara.cli:app"` in `pyproject.toml`).
- **Config:** `pydantic-settings` in `src/ara/settings.py` (never scatter raw `os.getenv("ARA_...")` calls).
- **Optional dependencies:** Provider-specific packages belong in `[project.optional-dependencies]` (`chatgpt`, `x`, `claude`, `google-ai`, `all`), not in core `dependencies`.

## Repository Layout

- `src/ara/agents/ara.yaml` — Declarative agent spec (`FileSystem`, `Shell`, `CodeMode`, `FallbackCompaction`, `RepoContext`, `Skills`, etc.).
- `src/ara/main.py` — Dynamic YAML loader (`load_agent`) resolving Harness capabilities on demand from `AgentSpec` via `ara._shims.main`. Exposes module-level `agent` for `pax --agent ara.main:agent`.
- `src/ara/settings.py` — Typed `AraSettings` and per-provider settings (`XProviderSettings`, `ClaudeProviderSettings`, `GoogleAIProviderSettings`).
- `src/ara/cli.py` — Typer + Rich CLI (`ara`, `ara list`, `ara providers`, `ara login`, `ara --web-remote`) forwarding all Pax native flags and subcommands (`config`, `plugins`, `sessions`, `update`, `--version`, `--pax-help`, `-p`, `-c`, `--resume`, `-w`).
- `src/ara/_shims/` — Quarantined compatibility shims isolated one module per upstream gap so they can be audited or deleted (`git rm`) when upstream catches up:
  - `main/` — Harness YAML-spec adapters (`fallback_compaction.py`, `skills.py`, `repair_tool_arguments.py`, `sub_agents.py`) behind `resolve_capability_type()`.
  - `cli/` — Pax/Click integration shims (`passthrough.py` `PaxPassthroughGroup`, `interactive.py` direct `chat()`, `web_remote.py` `_serve_web` + host probe).
- `src/ara/plugins/providers.py` — Pax `Plugin` (`AraProvidersPlugin`) registering `ModelProvider`, `PluginLogin`, and `/sync-models` for installed Ara providers.
- `src/ara/providers/`
  - `__init__.py` — Lazy provider registry (`resolve_model`), `genai-prices` `lookup_context_window()`, `discover_provider_models()`, `default_settings_for_model()`, `sync_models_to_pax()`, `ensure_initial_models_synced()`, `replace_codex_models_in_pax()`.
  - `_common.py` — Shared stdlib + core `pydantic_ai` helpers (`ToolResultPayload`, `serialize_tool_return()`, message/history flattening for stateful agentic backends) with zero optional-extra imports.
  - `_storage.py` — `JsonCredentialStore` (OS keyring with `0600` JSON fallback under `~/.config/ara/`).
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
   - When launching Pax via `chat()` or `_serve_web()`, set `run.code_mode=False` and `run.speculative_code_mode=False`, and omit Pax's stock `coder` plugin (load only `ara_providers`, plus `web` and `persistence` for `--web-remote`).
4. **Preserve Code Mode tool contracts in YAML:**
   - `Shell.default_timeout` must stay `<= 270` (hard limit of the persistent `shell` tool).
   - `SetToolMetadata(tools=["shell"], fold_into_code_mode=True)` folds `shell` into `run_code`.
   - Only tag side-effect-free tools (`read_file`, `list_files`, `grep`) as `read_only: true` for `speculate: declared`; never tag mutating tools (`shell`, `write_file`, `edit_file`).
   - Do not tag core tools with `searchable: true` or `ToolSearch` will hide them at session start.
5. **Preserve queue-suspended tool ownership in `FastMCPToolBridge`:**
   - Never execute Ara tools inside Claude Code or Antigravity directly; always yield `ToolCallPart` back to Pydantic AI and resume the suspended FastMCP handler when Pydantic AI returns `ToolReturnPart`.
6. **Keep provider extras lazy & optional:**
   - Never import `claude_agent_sdk`, `acp`, or `fastmcp` at top level in `cli.py`, `main.py`, `_shims/`, `providers/__init__.py`, `providers/_common.py`, or `plugins/providers.py`. Guard optional imports cleanly with helpful `uv sync --extra <name>` errors.
7. **Sanctioned protocols only:**
   - Never spoof client identity/fingerprint headers to bypass server-side checks.
8. **Quarantine and tag shims consistently:**
   - Place standalone Harness/Pax/Click compatibility adapters in `src/ara/_shims/main/` or `src/ara/_shims/cli/` (one module per upstream gap).
   - Keep small, provider-local workarounds co-located with their provider and tag every shim (in `_shims/` or co-located) with `SHIM(<upstream>):` + `Remove when:` so `rg "SHIM\(" src/` always gives a live index during dependency upgrades.

## Verification Commands

```bash
# Install / sync all provider extras
uv sync --extra all

# CLI & provider smoke checks
uv run ara --help
uv run ara list
uv run ara providers
uv run ara --version
uv run pax --version

# Sync models & default settings into Pax's /model menu
uv run ara providers --sync

# Audit all quarantined and co-located upstream shims
rg "SHIM\(" src/
```
