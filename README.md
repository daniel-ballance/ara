# Ara

YAML-driven [Pydantic AI](https://ai.pydantic.dev/) + Harness monorepo with a UI-free AG-UI 1.0 / A2UI v1.0 runtime (`ara-core`), Textual TUI (`ara-tui`), shared Svelte UI package (`ara-ui`), Svelte 5 Web UI (`ara-web`), Electron operational desktop console (`ara-app`), and standalone FastMCP 4 reference servers (`ara-mcp`).

## Requirements & Setup

- Python 3.15+ (`uv`) and Node.js 22+ (`pnpm`)

```bash
uv sync --extra all       # or individual extras: chatgpt, x, claude, google-ai, mcp, telemetry
pnpm install --frozen-lockfile
make web                  # build ara-web/dist/ and start ara serve at http://127.0.0.1:8000/
```

## Common Commands

```bash
uv run ara providers                     # provider install & sign-in status
uv run ara login <chatgpt|x|claude|google-ai>
uv run ara                               # Textual TUI
uv run ara run "Summarize pyproject.toml"
uv run ara serve --host 127.0.0.1 --port 8000
uv run ara-mcp-workbench                 # standalone FastMCP 4 reference server
make hygiene                             # static architecture, lints, deadcode, formal sync
make check                               # full verification suite
./verification/run-tla.sh                # TLA+ / TLC lifecycle model checks
```

## Workspace Components

| Package | Purpose |
|---|---|
| `ara-core/` | UI-free AG-UI 1.0 + A2UI v1.0 runtime, HTTP server, Hub, CLI, YAML agents, providers, extensions |
| `ara-tui/` | Textual AG-UI 1.0 terminal client |
| `ara-ui/` | Shared Svelte 5 A2UI visualizers, operational controls, and canonical TS protocol |
| `ara-web/` | Svelte 5 + Vite Web UI built to `ara-web/dist/` |
| `ara-app/` | Electron operational desktop console |
| `ara-mcp/` | Standalone FastMCP 4 servers (`workbench`, `netbox`, `kestra`, `fleet`) |

See [AGENTS.md](AGENTS.md).
