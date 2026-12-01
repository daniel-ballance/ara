# Ara

Minimal, YAML-driven [Pydantic AI](https://ai.pydantic.dev/) agents with [Pydantic AI Harness](https://github.com/pydantic/pydantic-ai) capabilities, **Code Mode** (eager + speculative execution), [Pydantic Pax](https://pydantic.dev/) terminal & remote Web UI, and cleanly separated subscription vs. API-key providers.

## Requirements

- **Python 3.15+** (uses PEP 810 `lazy import`)
- **[`uv`](https://docs.astral.sh/uv/)**

## Installation

Install the core package plus whichever provider extras you want:

```bash
# Everything (recommended)
uv sync --extra all

# Or pick individual provider extras:
uv sync --extra chatgpt     # OpenAI ChatGPT subscription (chatgpt:)
uv sync --extra x           # SpaceXSI / xAI The X Subscription (x:)
uv sync --extra claude      # Anthropic Claude subscription via Claude Agent SDK + FastMCP (claude:)
uv sync --extra google-ai   # Google Antigravity via ACP + FastMCP (google-ai:)
uv sync --extra mcp         # Reference FastMCP 4 (MCP 2.0) server + Tasks/Events shims
```

*(If you also want metered `xai:` API-key access via Pydantic AI's built-in xAI provider, add `xai-sdk`: `uv add xai-sdk`. The `openai`, `anthropic`, and `google-genai` SDKs are already included.)*

## Quick Start

```bash
# 1. Check provider install & sign-in status
uv run ara providers

# 2. Sign in to any subscription provider you need
uv run ara login chatgpt    # reuses existing Pax openai-codex / ~/.codex login if already signed in
uv run ara login x          # OAuth 2.0 Device Code flow (The X Subscription)
uv run ara login claude     # runs `claude auth login` (uses system Claude Code or SDK bundled binary)
uv run ara login google-ai  # runs `agy acp --login`

# 3. Discover live models & seed default /model settings in Pax
uv run ara providers --sync
# Optional: swap saved `openai-codex:*` rows in Pax's /model menu to `chatgpt:*`
uv run ara providers --sync --replace-codex

# 4. Launch Ara in Pax
uv run ara
uv run ara --model claude:claude-sonnet-5-5
uv run ara --model x:grok-4.5
uv run ara --model chatgpt:gpt-6.2-astra
uv run ara --model google-ai:gemini-4-neon
```

## Subscription vs. API-Key Providers

Ara uses distinct provider prefixes for subscription-backed access so (1) billing paths never mix and (2) OpenTelemetry / Logfire metrics stay cleanly separated from metered API usage.

| Backend | Subscription Prefix | Auth Mechanism | Metered API Prefix | API Key Env Var |
|---|---|---|---|---|
| OpenAI | `chatgpt:<model>` | PKCE OAuth (`OpenAICodexProvider`, reuses Pax `openai-codex` login) | `openai:<model>` | `OPENAI_API_KEY` |
| SpaceXSI / xAI | `x:<model>` | OAuth 2.0 Device Code (`auth.x.ai` → `api.x.ai/v1`) | `xai:<model>` | `XAI_API_KEY` *(needs `xai-sdk`)* |
| Anthropic | `claude:<model>` | Claude Agent SDK driving stripped-down Claude Code + FastMCP | `anthropic:<model>` | `ANTHROPIC_API_KEY` |
| Google | `google-ai:<model>` | ACP (`agy acp`) driving stripped-down Antigravity + FastMCP | `google:<model>` | `GEMINI_API_KEY` or `GOOGLE_API_KEY` |

### Using Metered API Keys (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `XAI_API_KEY`)

Export keys in your shell, put them in `.env` (loaded automatically on launch), or store them in Pax via `/keys`, then select the standard Pydantic AI provider prefix:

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

You can have **both** API keys and subscription logins configured at the same time—`claude:` unconditionally masks `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` (`""`) in the Claude Code subprocess and `google-ai:` unconditionally strips `GEMINI_API_KEY`/`GOOGLE_API_KEY` from the `agy acp` subprocess, while leaving your shell environment untouched for `anthropic:` / `google:` / `openai:` / `xai:`. You can switch freely mid-session with `/model` inside Pax.

## CLI Reference

All Pax native flags and subcommands pass straight through `ara`:

```bash
uv run ara                                  # interactive Pax session with Ara + all 4 providers
uv run ara -a researcher                    # launch src/ara/agents/researcher.yaml (or MODULE:ATTR)
uv run ara -m claude:claude-sonnet-5-5      # override model for this launch
uv run ara -p "Summarize pyproject.toml"    # Pax headless single-turn mode
uv run ara -c                               # continue the most recent Pax session in this dir
uv run ara --resume                         # open Pax's interactive session picker

uv run ara list                             # list YAML agent specs in src/ara/agents/
uv run ara providers [--sync] [--replace-codex]
uv run ara login <chatgpt|x|claude|google-ai>

uv run ara --help                           # Ara CLI help
uv run ara --pax-help                       # full Pax native CLI help

# Pax native subcommands work through both `ara` and `pax`:
uv run ara sessions | config | plugins | update
uv run pax ...                              # Pax's own CLI remains completely untouched
```

Inside Pax, Ara's plugin also adds `/login <provider>` and `/sync-models`.

### Remote Web UI (`--web-remote`)

When SSH'd into a remote machine, launch Pax's Web UI with Ara's agent and providers without trying to open a remote browser:

```bash
# Auto-binds to the server IP from $SSH_CONNECTION (e.g. Tailscale or LAN IP)
uv run ara --web-remote

# Pin a specific host/port/model
uv run ara --web-remote --web-host 100.64.0.42 --port 8765 -m x:grok-4.5
```

Over an untrusted network, bind to loopback and tunnel over SSH instead:

```bash
# On the remote host:
uv run ara --web-remote --web-host 127.0.0.1 --port 8765

# On your local machine (with your browser):
ssh -N -L 8765:127.0.0.1:8765 user@remote-host
# Then open the http://127.0.0.1:8765/?token=... URL printed by Ara.
```

## Configuration

### Agent Spec ([src/ara/agents/ara.yaml](src/ara/agents/ara.yaml))

[src/ara/main.py](src/ara/main.py) dynamically resolves any `pydantic_ai_harness` capability listed in YAML (with compatibility shims quarantined under [src/ara/_shims/main/](src/ara/_shims/main/)), so you can edit [ara.yaml](src/ara/agents/ara.yaml) without modifying Python.

By default, **all** Ara tools (`read_file`, `write_file`, `edit_file`, `list_files`, `grep`, and `shell` via `fold_into_code_mode: true`) are routed through `CodeMode`'s `run_code` Monty sandbox with `eager: true` and `speculate: declared` (with read-only tools tagged `read_only: true`).

### Pax Host Plugins (`metadata.pax_plugins` / TOML / Env)

When launching via `ara` or `ara --web-remote`, Ara loads its provider plugin (`ara_providers`) plus non-colliding Pax host plugins (`persistence`, `mcp`, `hooks`, `notifications`, `ask_user`), omitting Pax's stock `coder`, `repo_context`, `compaction`, `refinement`, and `observability` plugins so they don't collide with [ara.yaml](src/ara/agents/ara.yaml).

Plugin selection is layered (highest precedence first):

1. **Agent YAML `metadata.pax_plugins`** — schema-valid `AgentSpec.metadata` for per-agent control (omit it in a YAML spec to inherit your TOML/env config):
   ```yaml
   metadata:
     pax_plugins:
       - persistence
       - mcp
       - hooks
       - notifications
       - ask_user
   ```
   Entries can be any built-in Pax plugin ID (e.g. `persistence`, `mcp`, `hooks`, `notifications`, `ask_user`, `herdr`, `github`, `linear`) or a `{id, factory, settings?}` mapping for custom Pax plugins. *(Avoid putting secrets in `metadata:` since Pydantic AI forwards `agent.metadata` to run telemetry.)*
2. **Layered config (`AraSettings.pax_plugins`)** — `ARA_PAX_PLUGINS` > `.env` > `./.ara.toml` > `~/.config/ara/config.toml`:
   ```toml
   # ~/.config/ara/config.toml or ./.ara.toml
   pax_plugins = ["persistence", "mcp", "hooks"]
   ```
3. **Built-in defaults** — `persistence`, `mcp`, `hooks`, `notifications`, `ask_user` (always with `ara_providers`; `--web-remote` attaches Pax's `web` plugin and mirrors `ask_user` into its settings).

### Configuration Files & Environment Variables ([src/ara/settings.py](src/ara/settings.py))

Managed via `pydantic-settings` with precedence `env > .env > ./.ara.toml > ~/.config/ara/config.toml > defaults`:

| Variable | Default | Purpose |
|---|---|---|
| `ARA_AGENT` | `ara` | Default YAML spec stem in `src/ara/agents/` |
| `ARA_MODEL` | `None` | Default model override (used in headless mode) |
| `ARA_CONFIG_DIR` | `~/.config/ara` | Per-user config & credential fallback directory |
| `ARA_WEB_HOST` | `None` | Default bind host for `--web-remote` |
| `ARA_PAX_PLUGINS` | `None` | JSON list of Pax plugin IDs/mappings when not overridden in YAML `metadata.pax_plugins` |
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

[src/ara/mcp/workbench.py](src/ara/mcp/workbench.py) is a pure, standalone **FastMCP 4 / MCP 2.0 (`2026-07-28`)** reference server ("Ara Workbench") with zero Ara-specific shims—it works identically with `fastmcp.Client`, plain `pydantic-ai` (`MCPToolset`), Pax `/mcp`, Claude Code, or Cursor:

- **Typed Pydantic v2 `BaseModel` I/O & `outputSchema`** → automatically feeds Pydantic AI's `IncludeToolReturnSchemas` and `CodeMode` (`run_code`).
- **Explicit MCP `ToolAnnotations`** (`readOnlyHint`, `idempotentHint`, `destructiveHint`) → `readOnlyHint=True` automatically unlocks `CodeMode(speculate: declared)` without manual `SetToolMetadata` rules.
- **Tasks (`io.modelcontextprotocol/tasks`, SEP-2663) + Events (`io.modelcontextprotocol/events`, SEP-3415)** → `run_job` runs as a durable background task (`task=True`) and emits a typed `job.completed` event on finish/failure so subscribed hosts wake up over push with **zero polling**.
- **Interactive Elicitation (`ctx.elicit`), MCP Skills (`io.modelcontextprotocol/skills` via `SkillCatalogProvider`), Resources/Templates (`workbench://stats`, `workbench://notes/{note_id}`), and Prompts (`triage_notes`)**, backed by lifespan-managed SQLite.

```bash
# Run over stdio (drop-in for `.mcp.json` or Pax `/mcp install`)
uv run ara-mcp-workbench

# Or run over Streamable HTTP (for `MCP(url=...)` in YAML or remote clients)
uv run ara-mcp-workbench --transport http --host 127.0.0.1 --port 8765
```

To light up MCP 2.0 extensions that upstream `pydantic-ai` / `pydantic-ai-pax` do not wire natively yet, Ara quarantines four single-purpose shims under [src/ara/_shims/mcp/](src/ara/_shims/mcp/) (re-exported via the opt-in `mcp_extensions` Pax plugin):

- [events.py](src/ara/_shims/mcp/events.py) — `MCPEventSubscriber` (SEP-3415 push listener) + `MCPTaskEventBridge` supporting both **zero-poll `wait`** (via `pydantic_ai.external_events`) and **non-blocking `fire_and_wake`** (waking Pax via `host.submit_prompt`).
- [elicitation.py](src/ara/_shims/mcp/elicitation.py) — `make_ask_user_elicitation_handler()` bridging `ctx.elicit()` to Harness/Pax `AskUser` inline prompts.
- [skills.py](src/ara/_shims/mcp/skills.py) — `MCPSkillsCapability` discovering `io.modelcontextprotocol/skills` as deferred `read_only` tools.
- [resources_prompts.py](src/ara/_shims/mcp/resources_prompts.py) — `MCPResourcesAndPromptsCapability` exposing MCP resources, URI templates, and prompts as `read_only` tools for `CodeMode`.
- [plugin.py](src/ara/_shims/mcp/plugin.py) — `AraMCPExtensionsPlugin` (`mcp_extensions` in `metadata.pax_plugins` / `.ara.toml`), adding status-bar indicators, `/mcp-events`, and `/mcp-prompt`.

## Architecture

```text
src/ara/
├── __init__.py
├── settings.py                 # pydantic-settings typed config (ARA_*)
├── main.py                     # YAML-driven Agent loader
├── cli.py                      # Typer + Rich CLI, Pax passthrough, --web-remote
├── _shims/                     # Quarantined upstream compatibility shims (`rg "SHIM\(" src/`)
│   ├── main/                   # Harness YAML-spec adapters (1 module per gap)
│   ├── cli/                    # Pax/Click launcher, passthrough, and --web-remote shims
│   └── mcp/                    # MCP 2.0 client/host shims (events, elicitation, skills, resources/prompts, Pax plugin)
├── agents/
│   └── ara.yaml                # Default agent spec (CodeMode, FileSystem, Shell, Compaction)
├── mcp/
│   └── workbench.py            # Pure FastMCP 4 (MCP 2.0) reference server (`ara-mcp-workbench`)
├── plugins/
│   ├── pax.py                  # Layered Pax host-plugin resolution (`build_ara_pax_plugins`)
│   └── providers.py            # Pax Plugin registering ModelProvider, PluginLogin, /sync-models
└── providers/
    ├── __init__.py             # Lazy registry, genai-prices context windows, /model sync & defaults
    ├── _common.py              # Shared stdlib + core pydantic_ai message/tool helpers
    ├── _http.py                # Shared httpx2 async client factory
    ├── _storage.py             # OS keyring + 0600 JSON credential store
    ├── _mcp_bridge.py          # Reusable localhost Streamable HTTP FastMCP tool bridge
    ├── chatgpt/                # OpenAICodexProvider/Model branded as `chatgpt:`
    ├── x/                      # OAuth 2.0 Device Code + OpenAIResponsesModel (`x:`)
    ├── claude/                 # Claude Agent SDK driving stripped-down Claude Code (`claude:`)
    └── google_ai/              # ACP (`agy acp`) driving stripped-down Antigravity (`google-ai:`)
```

### How `claude:` and `google-ai:` keep Ara in charge

Both Claude Code and Antigravity are full agent harnesses, not raw completion APIs. Rather than handing tool execution over to them, [src/ara/providers/_mcp_bridge.py](src/ara/providers/_mcp_bridge.py) runs an ephemeral, bearer-authenticated localhost FastMCP Streamable HTTP server:

1. The backend launches stripped down (no built-in tools, no ambient settings/skills, Ara's system prompt injected, permission handler allowing only Ara's MCP tools).
2. When the backend calls an Ara MCP tool (e.g. `run_code`), the FastMCP handler suspends on an `asyncio.Future` and the `Model` yields a `ToolCallPart` back to Pydantic AI.
3. Pydantic AI executes `run_code` through `CodeMode` and all Ara capabilities (`FileSystem`, `Shell`, `ToolOutputLimits`, `DetectLoops`, compaction, Pax UI rendering) and sends the `ToolReturnPart` back on the next turn.
4. The bridge resolves the suspended `Future`, resuming the backend inside its live session and prompt cache.
