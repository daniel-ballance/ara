# From a typed tool to a live Canvas

Run `make examples` for steps 1–4 or `make reference` to include their contract tests. Step 5 runs independently. All five use scripted models and temporary data. Run commands from the repository root.

| Step | Entry point | What to look for |
|---|---|---|
| 1. Pydantic AI | [minimal_agent.py](minimal_agent.py) | A model requests one typed tool. The agent returns its result to the model and prints “Draft — Release notes”. |
| 2. FastMCP | [mcp_client.py](mcp_client.py) | An in-memory client lists the Workbench tools, saves a note and reads it back by tag. No agent participates. |
| 3. Harness CodeMode | [workbench.py](workbench.py) | One model call to `run_code` combines three MCP tools and returns a deletion preview. |
| 4. A2UI and AG-UI | [renderer.py](renderer.py) | A simulated renderer advertises a temperature display. A scripted agent discovers its schema and emits a Canvas commit. The client prints 21.5 °C. |
| 5. Web demo | [demo.py](demo.py) | `make demo` connects the Svelte UI to Ara with a scripted model and an in-process Workbench server. |

## Configure and observe an agent

- [Agent construction](agent-construction.md) covers tool concurrency, capability names and nested workspace policies.
- [Browser, file and model capabilities](agent-capabilities.md) covers isolated profiles, fallback, installed capabilities, direct Gemini caching and remote workspaces.
- [Agent intelligence](agent-intelligence.md) covers Adaptive effort, model-specific instructions and structured workflow results.
- [Conversation recall and compaction](../benchmarks/compaction.md) describes SQLite indexing, the scan fallback and an offline benchmark.

During a run, Ara reports compaction requests and completed attempts separately. A strategy can decline a request. The reported summary size counts output tokens for that attempt, while the next model response supplies the updated context usage. The notices omit the conversation, compaction focus and tool arguments.

When performance collection is enabled, turn samples include the peak number of live tasks reported by Pydantic AI and the reasoning tokens reported in terminal usage. Reasoning is part of output usage. Providers can omit it. Cross-turn MCP tasks continue to use FastMCP Events.

## Try the web demo

Run `make demo` and open [http://127.0.0.1:8765/](http://127.0.0.1:8765/). Pick a suggestion, then type the remaining prompts in the same thread. The [starter prompts](demo-prompts.mjs) belong to a web extension in the temporary workspace.

| Prompt | What to inspect |
|---|---|
| `catalog` | The names come from this browser. Find `StockTicker` alongside the shared components. |
| `show donut` | Look for `search_ui_components`, `describe_ui_components` and `render_surface` in the terminal. The model selects the requested variant from the advertised enum. |
| `show ticker` | The web extension supplies the schema, sample quote and formatting. Try [changing the example](#add-a-client-owned-component). |
| `workbench` | On **Notes**, enter an ID, title and body. Save, choose **Delete Note**, read the preview and cancel. The note stays in the table. |

To trace a turn, open the browser’s Network panel before reloading. Find the [capability registration](../ara-web/src/lib/uiCapabilities.ts) at `PUT /ui/capabilities`. Compare its `clientId` with the [run request](../ara-web/src/lib/stores/runCommands.ts) sent to `POST /threads/{id}/runs`. [Turn setup](../ara-core/src/ara/core/runtime/turn.py) selects that renderer’s catalog. Follow `scripted_model` in [demo.py](demo.py) through [discovery](../ara-core/src/ara/core/a2ui_catalog.py) and [surface validation](../ara-core/src/ara/core/a2ui/builders.py). For a compact printout of the AG-UI events, run `uv run --extra mcp python examples/renderer.py`.

The demo trusts only its temporary copy of the example assets. It needs no local `.mcp.json` or provider login. Press **Ctrl+C** to discard the workspace. For persistent notes and a configured model, use the [standalone setup](#use-the-interactive-canvas).

## Follow an agent turn

Run `uv run --extra mcp python examples/workbench.py`. Look for a preview containing “Release notes” and a timestamp. The example never sends a delete request.

1. [The scripted model](workbench.py) streams a `run_code` call. Change `PROGRAM` to experiment with a different sequence of tools. The model is deterministic so no provider credentials are needed.
2. Pydantic AI Harness runs the program through `CodeMode`. The MCP toolset exposes the server's typed inputs, return schemas and tool annotations. The program writes a note, queries it by tag and passes its ID to `preview_note_delete`.
3. [Workbench's store](../ara-mcp/src/ara/mcp/store.py) reads the saved note and hashes the full record. The preview displays the title and revision time while keeping the body out of the response.
4. Pydantic AI delivers the tool result to the model as a `ToolReturnPart`. The scripted model returns it as text. Closing the in-memory server discards the sample data.

## Use the interactive Canvas

After [installing the workspace dependencies](../README.md#run-the-web-app), merge this entry into the repository's local `.mcp.json`. Preserve any other servers. The name `workbench` matches the tool bindings in [the template](../.ara/canvases/workbench-console.yaml).

```json
{
  "mcpServers": {
    "workbench": {
      "command": "uv",
      "args": ["run", "ara-mcp-workbench"],
      "events": ["job.completed"],
      "task_tools": ["run_job"]
    }
  }
}
```

Review the project commands and code first. Running `uv run ara trust .` grants workspace trust, including local plugins and MCP commands. Run `make web` and open the repository as a project. In a fresh thread, choose **Canvas → Templates → Workbench Console**. The template defaults to replacing the current Canvas. The standalone server stores its data in `.ara-workbench.db` in its working directory.

- **Notes** — Enter a unique ID, title and body. Save and check the table. Choose **Delete Note**, inspect the saved revision and cancel. The row should remain.
- **Stale approval** — Open the same database through a second session and edit the note while the first session shows the preview. Submitting the old approval must leave the edit intact. Request a fresh preview to delete it.
- **Jobs** — Run a two-step job and inspect the recorded result. Compare the [event tests](../ara-core/tests/test_mcp_shims.py) for waiting on a completion event and waking a session after returning a task handle.

To undo trust granted for this exercise, run `uv run ara trust --revoke .`. Remove only the Workbench configuration entry you added.

## Trace a Canvas action

A2UI describes the components and their data bindings. AG-UI carries agent events. Ara also exposes HTTP routes for direct Canvas interactions, so a button can run without starting a model turn.

| Step | Where to look | What to observe |
|---|---|---|
| Render | [Canvas template](../.ara/canvases/workbench-console.yaml) | The editor binds fields to `/form`. The table reads `/notes/items` and refreshes after writes. |
| Dispatch | [Thread actions](../ara-core/src/ara/core/http/canvas_actions.py) | The client sends the tile instance, surface, action and source component to the owning scope. |
| Preview | [Binding executor](../ara-core/src/ara/core/codrive/execution.py) | The executor calls a read-only preview and returns `confirmation_required`. An HTTP 200 alone does not indicate a completed write. |
| Approve | [Confirmation policy](../ara-core/src/ara/core/codrive/policy.py) | Ara binds a single-use token to the scope, arguments and plan digest. The client returns the displayed token and digest. |
| Commit | [Workbench store](../ara-mcp/src/ara/mcp/store.py) | A SQLite write transaction checks the current revision, deletes the note and records a retry receipt. Replaying the same request cannot delete a newly created replacement. |

The approval token belongs to Ara. The digest detects revisions and the idempotency key identifies retries. Neither grants authorization. Standalone MCP clients can omit `confirm` to use elicitation. A client that supplies `confirm=true` is responsible for collecting approval.

## What belongs to each layer?

| Layer | Responsibility |
|---|---|
| Upstream libraries | Pydantic AI owns tool execution. Harness supplies CodeMode. FastMCP exposes tools, resources, prompts, elicitation, tasks and events. |
| Ara runtime | [Agent profiles](../ara-core/src/ara/agents/), [AG-UI streaming](../ara-core/src/ara/core/runtime/agui.py), [client component discovery](../ara-core/src/ara/core/a2ui/client_catalog.py), persisted surfaces and approval policy. |
| Clients | Web and Electron share [action requests and response checks](../ara-ui/src/protocol/surfaceActions.ts), [confirmation state](../ara-ui/src/canvas/canvasConfirmation.svelte.ts) and [preview formatting](../ara-ui/src/a2ui/toolPreview.ts). Textual renders a [confirmation card](../ara-tui/src/ara/tui/widgets/canvas_confirm.py). Each client returns the server-issued challenge. |
| Compatibility code | [Host adapters](../ara-core/src/ara/_shims/mcp/) connect events and elicitation to agent sessions. The [provider bridge](../ara-core/src/ara/providers/_mcp_bridge.py) suspends a tool request until Pydantic AI returns the result. The standalone MCP server imports neither. |

## Negotiate a renderer catalog

Run `uv run --extra mcp python examples/renderer.py`. The example uses Ara's real HTTP routes in process. Change the Celsius value in the catalog example and rerun it. The scripted model only knows the search term “temperature” and the discovery tools.

1. Read `a2uiAgentCapabilities` from `GET /ui/capabilities`. The `1.0` entry lists the Basic and Ara catalog IDs and declares `acceptsInlineCatalogs`.
2. Send a `clientId` and `a2uiRendererCapabilities` to `PUT /ui/capabilities`. Under `1.0`, put known IDs in `supportedCatalogIds` in preference order and new catalog documents in `inlineCatalogs`. The [SDK resolver](../ara-core/src/ara/core/a2ui/negotiation.py) selects shared IDs followed by inline catalogs. Inspect `activeCatalogIds` in the response. A rejected registration leaves the previous one intact.
3. Send the same ID in `forwardedProps.ara.clientId` on `POST /ag-ui`. Watch the event stream for `search_ui_components`, `describe_ui_components`, `render_surface`, `ara.canvas.commit` and `RUN_FINISHED`. The client reads the component from the commit. Its UI implementation stays local.
4. To mix a Basic layout and an inline component, keep the component's `@catalogId` from discovery. The [negotiation tests](../ara-core/tests/test_a2ui_negotiation.py) show how validation applies each catalog's constraints and how visibility changes between clients.

The capability objects follow the [A2UI 1.0 schemas](https://a2ui.org/specification/v1.0/schemas/). Ara owns the HTTP registration route and binds the result to the turn. Ara accepts declarative visual components with object schemas, a constant `component` name, local schema references and optional examples. Inline catalogs cannot replace built-ins, supply functions or change approval policy. Register the catalog again after a server restart or lease expiry before editing a surface that uses it.

## How an interface teaches the agent

The agent prompt explains when to present a visual and how to search. Each interface supplies the descriptions, examples and limits for what it can display. Compare the following turns using the same backend.

| Renderer | Search for `donut` | Source |
|---|---|---|
| Web or desktop | The agent finds `Chart`. Its `chartType` enum includes `donut`. | [Visual catalog](../ara-ui/src/ara/ui_catalog/visuals.json) sent in `inlineCatalogs` |
| Terminal | The search returns no donut chart. The terminal offers horizontal bars for one series. | [Terminal variant](../ara-ui/src/ara/ui_catalog/__init__.py) |
| Text-only interface | Only the advertised text component is available. | [Per-renderer tests](../ara-core/tests/test_a2ui_negotiation.py) |

The [shared capability builder](../ara-ui/src/catalog.ts) and [terminal client](../ara-tui/src/ara/tui/widgets/a2ui/capabilities.py) filter the catalog to mounted renderers. They send [descriptions for shared components](../ara-ui/src/ara/ui_catalog/components.json) through `componentSpecs`. Basic schemas come from the SDK. The server protects action-bearing controls, checks the resulting surface against the selected schemas and retains authority over tool execution.

`ara-core` can run without `ara-ui-catalog`. The full workspace installs that data package with the TUI so legacy clients, headless sessions and saved surfaces have defaults. Negotiated turns use the renderer’s inline schemas. A new visualizer needs a renderer and a declarative schema on the interface side.

## Add a client-owned component

[StockTicker](stock-ticker.mjs) registers a renderer and its schema together. It formats supplied numbers locally. It has no market data connection, Python renderer or agent plugin.

**Try a change in the demo.** Stop `make demo`. In [stock-ticker.mjs](stock-ticker.mjs), add `'watchlist'` to `keywords` and change the example price to `42.5`. Restart `make demo`, reopen the root URL and send `show watchlist`. Look for **NVDA $42.50 (+1.2%)**. The Python model stays unchanged. Restore the sample values after the exercise, since the [web contract test](../ara-web/src/lib/uiCapabilities.test.ts) checks the original example.

To try it in a trusted web workspace, copy the file into that workspace's `.ara/web/` directory and reload the web client. Ask the agent to “Show a sample TEST quote at $42.50, up 1.2%, using the client’s stock ticker.” The example stays opt-in so other workspaces keep their own catalogs.

1. The [web client](../ara-web/src/lib/uiCapabilities.ts) sends `PUT /ui/capabilities` with a client ID, its preferred catalogs, component names, functions and `componentSpecs`. A custom spec supplies JSON Schema properties, required fields, a description, search terms and an example. Pass `props: {}` for a component without properties.
2. The client supplies the same ID on the run as `clientId`, or as `forwardedProps.ara.clientId` for direct AG-UI streaming. [Ara selects the manifest for that turn](../ara-core/src/ara/core/runtime/turn.py). Without a client ID, matching connected peers can supply a common manifest. Headless runs fall back to the default catalog.
3. The agent calls `search_ui_components` by intent and `describe_ui_components` for the exact properties and example. [The runtime](../ara-core/src/ara/core/a2ui_catalog.py) derives the validation schema from the same declaration. The web client resolves data bindings and calls the renderer.
4. If a new component or nested `@call` falls outside the advertised lists, Canvas returns `unsupported_client_feature` before committing the edit. An empty list means no support. Omitting a list preserves the default behavior for older clients. Existing surfaces can still be read on other clients.

The web, desktop and terminal clients advertise Basic and Ara and narrow them to the components and functions they implement. Ara's compact `componentSpecs` format remains available for rendering notes and client extensions to the Ara catalog. Existing clients can continue to omit `a2uiRendererCapabilities`.

Run `make reference` for the [scripted agent discovery test](../ara-core/tests/test_client_ui_discovery.py) and `pnpm --filter ara-web exec vitest run src/lib/uiCapabilities.test.ts` to check the actual JavaScript renderer, updates and removal.

## Reproduce a failure

| Question | Executable check |
|---|---|
| Can an edit invalidate a preview across two connections and a restart? | `uv run pytest -q ara-mcp/tests/test_mcp_guarded_writes.py` |
| Does the actual template save a note, reject stale approval and honor the selected step count? | `uv run pytest -q ara-core/tests/test_workbench_reference.py` |
| What happens when a paginated source fails on refresh? | `uv run pytest -q ara-core/tests/test_query_recipes.py` |
| Can a Live Board retry a failed write against a different scope? | `pnpm --filter ara-web exec vitest run src/components/BotBoardView.test.ts` |
| Can a stale preview authorize a write in the bounded lifecycle model? | `./verification/run-tla.sh module_ops` checks `PreviewBoundExecution` and the other [invariants](../verification/tla/module_ops/ModuleOps.cfg). |
