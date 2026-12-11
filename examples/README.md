# Workbench walkthrough

The example has two entry points. A scripted agent calls tools in Python. A user can reach the same tools through a saved Canvas. Both use the [Workbench server](../ara-mcp/src/ara/mcp/workbench.py).

## Follow an agent turn

Run `uv run --extra all python examples/workbench.py` for the short demo, or `make reference` to run the demo and its contract tests. Look for a preview containing “Release notes” and a timestamp. The example never sends a delete request.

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

## Add a client-owned component

[StockTicker](stock-ticker.mjs) registers a renderer and its schema together. It formats supplied numbers locally. It has no market data connection, Python renderer or agent plugin.

To try it in a trusted web workspace, copy the file into that workspace's `.ara/web/` directory and reload the web client. Ask the agent to “Show a sample TEST quote at $42.50, up 1.2%, using the client’s stock ticker.” The example stays opt-in so other workspaces keep their own catalogs.

1. The [web client](../ara-web/src/lib/uiCapabilities.ts) sends `PUT /ui/capabilities` with a client ID, component names, functions and `componentSpecs`. A custom spec supplies JSON Schema properties, required fields, a description, search terms and an example. Pass `props: {}` for a component without properties.
2. The client supplies the same ID on the run as `clientId`, or as `forwardedProps.ara.clientId` for direct AG-UI streaming. [Ara selects the manifest for that turn](../ara-core/src/ara/core/runtime/turn.py). Without a client ID, matching connected peers can supply a common manifest. Headless runs fall back to the default catalog.
3. The agent calls `search_ui_components` by intent and `describe_ui_components` for the exact properties and example. [The runtime](../ara-core/src/ara/core/a2ui_catalog.py) derives the validation schema from the same declaration. The web client resolves data bindings and calls the renderer.
4. If a new component or nested `@call` falls outside the advertised lists, Canvas returns `unsupported_client_feature` before committing the edit. An empty list means no support. Omitting a list preserves the default behavior for older clients. Existing surfaces can still be read on other clients.

[A2UI 1.0](https://a2ui.org/specification/v1.0/schemas/) defines renderer catalog IDs and optional inline catalogs. Ara uses its own capability endpoint and compact schema format with the A2UI SDK. Built-in schemas and action policy stay in core. Clients can describe rendering limitations and add new visualizers. Advertising a function name only selects among functions the catalog already understands.

Run `make reference` for the [scripted agent discovery test](../ara-core/tests/test_client_ui_discovery.py) and `pnpm --filter ara-web exec vitest run src/lib/uiCapabilities.test.ts` to check the actual JavaScript renderer, updates and removal.

## Reproduce a failure

| Question | Executable check |
|---|---|
| Can an edit invalidate a preview across two connections and a restart? | `uv run pytest -q ara-mcp/tests/test_mcp_guarded_writes.py` |
| Does the actual template save a note, reject stale approval and honor the selected step count? | `uv run pytest -q ara-core/tests/test_workbench_reference.py` |
| What happens when a paginated source fails on refresh? | `uv run pytest -q ara-core/tests/test_query_recipes.py` |
| Can a Live Board retry a failed write against a different scope? | `pnpm --filter ara-web exec vitest run src/components/BotBoardView.test.ts` |
| Can a stale preview authorize a write in the bounded lifecycle model? | `./verification/run-tla.sh module_ops` checks `PreviewBoundExecution` and the other [invariants](../verification/tla/module_ops/ModuleOps.cfg). |
