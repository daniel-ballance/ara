# Ara

Ara is a reference implementation of an agent application built with [Pydantic AI](https://ai.pydantic.dev/), Pydantic AI Harness, FastMCP, AG-UI and A2UI. A single Python runtime serves a web app, an Electron console and a Textual terminal client.

## Run the reference examples

With Python 3.15+, `uv` and Make installed, run the following from the repository root.

```bash
make reference
```

Start with one typed tool, call Workbench directly through FastMCP, then let a scripted agent compose tools using Harness CodeMode. The last example streams a Canvas update over AG-UI using a component defined entirely by the renderer. The command also runs contract tests for discovery, approvals, cancellation, task events and the Workbench Canvas. No API key, Docker service or JavaScript build is needed.

- [Run each example independently](examples/README.md)
- [Follow a tool call, open the interactive Canvas and try a stale approval](examples/README.md#follow-an-agent-turn)
- [Negotiate a client-defined A2UI catalog](examples/README.md#negotiate-a-renderer-catalog)
- [Teach the agent a new component from the web client](examples/README.md#add-a-client-owned-component)
- [Check upstream compatibility and see which adapters Ara still needs](examples/upstream-alignment.md)

## Run the web app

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
make check                               # hygiene, tests, builds and diff checks
./verification/run-tla.sh                # TLA+ / TLC lifecycle model checks
```

## Workspace Components

| Package | Purpose |
|---|---|
| `ara-core/` | UI-free AG-UI 1.0 + A2UI v1.0 runtime, HTTP server, Hub, CLI, YAML agents, providers, extensions |
| `ara-tui/` | Textual AG-UI 1.0 terminal client |
| `ara-ui/` | [Renderer catalogs](ara-ui/src/ara/ui_catalog/), Svelte 5 visualizers, operational controls and TypeScript protocol |
| `ara-web/` | Svelte 5 + Vite Web UI built to `ara-web/dist/` |
| `ara-app/` | Electron operational desktop console |
| `ara-mcp/` | Standalone FastMCP 4 Workbench server with Notes and Jobs |

See [AGENTS.md](AGENTS.md) for contributor checks and [the deployment guide](scripts/deploy/README.md) for running the latest push to `main` on a private host.
