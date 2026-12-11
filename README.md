# Ara

Ara is a reference implementation of an agent application built with [Pydantic AI](https://ai.pydantic.dev/), Pydantic AI Harness, FastMCP, AG-UI and A2UI. A single Python runtime serves a web app, an Electron console and a Textual terminal client.

## Try Ara without credentials

Start in the repository root with Make, `uv` and Python 3.15+. For the web demo, also install Node.js 22+ and `pnpm`. The first run installs dependencies.

| Goal | Command | What you’ll see |
|---|---|---|
| Try the web app | `make demo` | Open [localhost on port 8765](http://127.0.0.1:8765/). Choose **Show a donut chart** or **Open Workbench**. |
| Read the stack one layer at a time | `make examples` | Four small scripts go from a typed tool call to an AG-UI stream carrying a renderer-defined component. Python only. |
| Verify the examples | `make reference` | The same scripts plus contract tests for discovery, approvals, cancellation, tasks and Canvas. Python only. |

The demo uses the real browser client, Ara runtime and an in-process FastMCP server. A scripted Pydantic AI model handles a small set of prompts. Watch the terminal for tool calls. **Ctrl+C** stops the server and discards demo notes and conversations. Use `make demo DEMO_PORT=8766` if the port is taken.

- [Follow a request from the browser to the model and back](examples/README.md#try-the-web-demo)
- [Change a component using only the interface](examples/README.md#add-a-client-owned-component)
- [Trace a Workbench action and test stale approval](examples/README.md#use-the-interactive-canvas)
- [Negotiate a client-defined A2UI catalog](examples/README.md#negotiate-a-renderer-catalog)
- [Check upstream compatibility and Ara’s adapters](examples/upstream-alignment.md)

## Run the web app

For open-ended prompts, set up a provider. The following example uses ChatGPT. Run `uv run ara login --help` for other sign-in options.

```bash
make setup
uv run ara providers
uv run ara login chatgpt
make web                  # http://127.0.0.1:8000/
```

For UI development, `make dev` starts the Python server and Vite with hot reload at [localhost:5173](http://localhost:5173/). If another service uses port 8000, set `PORT=8001` on either Make command.

## Common Commands

```bash
make help                                # available targets and overrides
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
