# Ara

Minimal, YAML-driven [Pydantic AI](https://ai.pydantic.dev/) agents with [Pydantic AI Harness](https://github.com/pydantic/pydantic-ai) capabilities, **Code Mode** (eager + speculative execution), a standalone Pi-inspired **Textual AG-UI 1.0 TUI** (`ara-tui`), a UI-free **AG-UI 1.0 server** (`ara serve`), and cleanly separated subscription vs. API-key providers.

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
uv run ara                                      # launch Textual AG-UI TUI in-process
uv run ara -a py                                # launch src/ara/agents/py.yaml
uv run ara -m chatgpt:gpt-6.2-sol               # override model for this launch
uv run ara -p "Summarize pyproject.toml"        # open TUI and submit an initial prompt
uv run ara --permission-mode read-only          # permission mode: full | auto | read-only
uv run ara --url http://127.0.0.1:8000/ag-ui    # attach TUI to a running `ara serve` server

uv run ara serve --host 127.0.0.1 --port 8000   # serve ara-core over AG-UI 1.0 HTTP SSE
uv run ara list                                 # list YAML agent specs in src/ara/agents/
uv run ara providers [--models]                 # show provider status (and optional live catalog)
uv run ara login <chatgpt|x|claude|google-ai>   # sign in to a subscription provider
```

## Extensions & Customizations

Ara separates **portable Core Plugins** (tools, capabilities, hooks, slash commands, prompt templates, live A2UI surfaces & status chips — usable across TUI, web, and headless `ara serve`) from **interface-only TUI Customizations** (custom Textual A2UI renderers and `.toml` themes). See [docs/extensions.md](docs/extensions.md) for full examples.

## Configuration

### Agent Specs ([src/ara/agents/](src/ara/agents/))

[src/ara/main.py](src/ara/main.py) dynamically resolves any `pydantic_ai_harness` capability listed in YAML (with compatibility shims quarantined under [src/ara/_shims/main/](src/ara/_shims/main/)), so you can edit [ara.yaml](src/ara/agents/ara.yaml) or [py.yaml](src/ara/agents/py.yaml) without modifying Python.

### Configuration Files & Environment Variables ([src/ara/settings.py](src/ara/settings.py))

Managed via `pydantic-settings` with precedence `env > .env > ./.ara.toml > ~/.config/ara/config.toml > defaults`:

| Variable | Default | Purpose |
|---|---|---|
| `ARA_AGENT` | `ara` | Default YAML spec stem in `src/ara/agents/` |
| `ARA_MODEL` | `None` | Default model override |
| `ARA_CONFIG_DIR` | `~/.config/ara` | Per-user config & credential fallback directory |
| `ARA_TUI_THEME` | `ara` | Default TUI theme name |
| `ARA_TUI_PERMISSION_MODE` | `auto` | Default permission mode (`full`, `auto`, `read-only`) |
| `ARA_TUI_URL` | `None` | Default AG-UI HTTP SSE endpoint for `ara` |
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

[src/ara/mcp/workbench.py](src/ara/mcp/workbench.py) is a pure, standalone **FastMCP 4 / MCP 2.0 (`2026-07-28`)** reference server ("Ara Workbench") with zero Ara-specific shims—it works identically with `fastmcp.Client`, plain `pydantic-ai` (`MCPToolset`), Claude Code, or Cursor:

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

To light up MCP 2.0 extensions that upstream `pydantic-ai` / `pydantic-ai-harness` do not wire natively yet, Ara quarantines four single-purpose shims under [src/ara/_shims/mcp/](src/ara/_shims/mcp/):

- [events.py](src/ara/_shims/mcp/events.py) — `MCPEventSubscriber` (SEP-3415 push listener) + `MCPTaskEventBridge` supporting both **zero-poll `wait`** (via `pydantic_ai.external_events`) and **non-blocking `fire_and_wake`**.
- [elicitation.py](src/ara/_shims/mcp/elicitation.py) — `make_ask_user_elicitation_handler()` bridging `ctx.elicit()` to Harness `AskUser` answerers.
- [skills.py](src/ara/_shims/mcp/skills.py) — `MCPSkillsCapability` discovering `io.modelcontextprotocol/skills` as deferred `read_only` tools.
- [resources_prompts.py](src/ara/_shims/mcp/resources_prompts.py) — `MCPResourcesAndPromptsCapability` exposing MCP resources, URI templates, and prompts as `read_only` tools for `CodeMode`.

## Architecture

```text
src/ara/
├── __init__.py
├── settings.py                 # pydantic-settings typed config (ARA_*)
├── main.py                     # YAML-driven Agent loader
├── cli.py                      # Typer + Rich CLI (`ara`, `ara serve`, `ara list`, `ara providers`, `ara login`)
├── core/                       # UI-framework-free AG-UI 1.0 runtime (`ara-core`)
│   ├── session.py              # AraRuntime, AraAGUIAdapter, AraAGUIEventStream
│   ├── server.py               # Starlette AG-UI 1.0 HTTP SSE server (`ara serve`)
│   ├── a2ui.py                 # A2UI custom events & StatusChip capability
│   └── plugins.py              # Portable Core Plugins & prompt templates
├── tui/                        # Pi-inspired Textual AG-UI 1.0 client (`ara-tui`)
│   ├── app.py                  # AraTuiApp & launch_tui()
│   ├── state.py                # AG-UI event reducer & A2UI surface store
│   ├── transport.py            # InProcessAGUITransport & HttpAGUITransport
│   ├── customizations.py       # Interface-only A2UI widget renderers & themes
│   └── widgets/                # Transcript blocks, A2UI surfaces, composer, footer, interrupts
├── _shims/                     # Quarantined upstream compatibility shims (`rg "SHIM\(" src/`)
│   ├── main/                   # Harness YAML-spec adapters (1 module per gap)
│   └── mcp/                    # MCP 2.0 client/host shims (events, elicitation, skills, resources/prompts)
├── agents/
│   ├── ara.yaml                # Kitchen-sink experimental agent spec
│   └── py.yaml                 # Minimal Pi-inspired coding agent spec
├── mcp/
│   └── workbench.py            # Pure FastMCP 4 (MCP 2.0) reference server (`ara-mcp-workbench`)
└── providers/
    ├── __init__.py             # Lazy registry & genai-prices context windows
    ├── _common.py              # Shared stdlib + core pydantic_ai message/tool helpers
    ├── _http.py                # Shared httpx2 async client factory
    ├── _storage.py             # OS keyring + 0600 JSON credential store
    ├── _mcp_bridge.py          # Reusable localhost Streamable HTTP FastMCP tool bridge
    ├── chatgpt/                # OpenAICodexProvider/Model branded as `chatgpt:`
    ├── x/                      # OAuth 2.0 Device Code + OpenAIResponsesModel (`x:`)
    ├── claude/                 # Claude Agent SDK driving stripped-down Claude Code (`claude:`)
    └── google_ai/              # ACP (`agy acp`) driving stripped-down Antigravity (`google-ai:`)
```
