# Which parts of Ara still need adapters?

Dependency review 2026-12-12, Python 3.15.2. Start with the [reference examples](README.md) for a working example of the boundaries below.

The workspace uses Pydantic AI Slim 2.81.0, Harness 0.81.0 and FastMCP 4.2.9. Ara declares the FastMCP client directly and uses Pydantic AI's `MCPToolset` with that client. The lockfile records the tested versions. The manifests use minimum versions and no resolver overrides.

## Why Ara declares the MCP client directly

Pydantic AI's optional `mcp` extra caps FastMCP Slim below 4.2.6 in releases 2.78 through 2.81. [Upstream issue 15175](https://github.com/pydantic/pydantic-ai/issues/15175) tracks a stdio process that can survive when a toolset drops a kept-alive transport. FastMCP Events needs at least 4.2.6.

Ara's [connection owner](../ara-core/src/ara/core/mcp_connection.py) sets `keep_alive=False` on stdio transports, keeps the client open for the connection lifetime and explicitly closes it on teardown. The [lifecycle test](../ara-core/tests/test_mcp_stdio_lifecycle.py) checks the child processes exit on reconnect and shutdown. Use that owner for stdio. Revisit the extra when upstream lifts its cap and rerun the probe when changing either dependency.

## Reproduce the dependency checks

[The probe](../scripts/deps/test-upstream.sh) clones committed HEAD and its history into a temporary directory. It resolves the requested packages, runs Workbench and exercises the Python integration tests. The [dependency guide](../scripts/deps/README.md) describes scheduled checks, minimum and latest installations, update PRs and the native capability report. Local edits are excluded. Run `make check` before adopting an upgrade.

```bash
scripts/deps/test-upstream.sh
scripts/deps/test-upstream.sh fastmcp==4.2.9
scripts/deps/test-upstream.sh pydantic-ai-slim==2.81.0 pydantic-ai-harness==0.81.0
```

## What can be removed?

Run `make shims` to locate adapters and `uv run python scripts/deps/native_report.py` to probe individual YAML overrides in isolated subprocesses. The current stack failed a focused test for each of the 14 overrides when disabled separately. Inspect the specific failure before deciding whether an upstream change replaces an adapter.

| YAML adapter | What failed without it on Harness 0.81 and Pydantic AI 2.81 |
|---|---|
| Advisor, FileUnderstanding | Both rejected per-model `settings`. Ara also resolves custom provider names for their child agents. |
| ModelFallback | Native YAML accepted model names only. Ara delegates retry policy to the native parser and binds per-model settings separately. |
| CDPBrowser | A YAML driver mapping stayed a dictionary. Ara constructs a `CDPDriver` and leaves browser startup and shutdown to Harness. |
| ClearToolResults | The native strategy rejected `max_fraction`. Ara attaches a separate 70% threshold scoped to this strategy by object identity. |
| CompactionThreshold | A model with no known window skipped general compaction at 180k tokens. Ara falls back to a 200k window at an 85% threshold. |
| FallbackCompaction | A nested summary strategy remained a mapping. Ara uses Pydantic AI's nested spec loader to build the chain. |
| CodeMode | The native catalog exposed `read_tool_result` even with `read_file` available. Filtering must happen before catalog construction. |
| ConversationSearch | Native construction rejected `backend`. Ara builds a live history source and selects indexed lookup where supported. |
| DynamicWorkflow, SubAgents | Neither had a native serialization name. Keep workspace isolation, cancellation, model menus and task controls covered when retesting. |
| Memory | The native YAML loader rejected `scanner`. |
| Skills | Local home paths remained unexpanded. Check package discovery, hard read-only profiles and artifact scanning too. |
| RepairToolArguments | Native construction imported `json_repair` before the first run. |

Harness handles deferred browser startup and model-requested compaction directly. Custom profiles should rename `CurrentTime` to `AnnounceCurrentTime`, remove `strategy` from `CompactOnRequest` and move the summarizer's `max_fraction` into a sibling `CompactionThreshold.fraction`. With background compaction, keep `FallbackCompaction.max_fraction` for sizing the background job. See the [main profile](../ara-core/src/ara/agents/ara.yaml).

## Who owns outstanding work?

The [MCP event bridge](../ara-core/src/ara/_shims/mcp/events.py) registers server tasks with `RunContext.in_flight`. A waiting tool belongs to its run. On timeout or cancellation it requests cooperative cancellation from the server if submission returned a task handle. A detached task survives the turn, settles when its completion arrives and wakes its original session. Direct Canvas actions have no agent run. The connection owns their push subscription along with the other cross-turn subscriptions. Duplicate and unrelated events are ignored.

Canvas tools declare read and mutation hints through `ToolAnnotations`. Workflow execution, query recipes and configured MCP tasks declare `long_running`. Harness 0.81 CodeMode still uses `metadata.read_only` or MCP's `readOnlyHint` for speculation. Keep these synchronized on eligible tools. Ara's permission and approval checks remain authoritative.

## Where can the renderer integration get simpler?

- **Catalog selection** belongs to the [A2UI SDK resolver](../ara-core/src/ara/core/a2ui/negotiation.py). It orders registered and inline catalogs. Ara selects a default that covers the current surface and keeps its ID for subsequent edits. Discovery and validation use the same inline schema.
- **Component discovery** starts with the [interface catalogs](../ara-ui/src/ara/ui_catalog/). The client supplies descriptions, keywords, constraints and examples. [Core](../ara-core/src/ara/core/a2ui_catalog.py) searches those declarations and projects their schemas into tool results. The generic agent prompt contains no visualization menu.
- **Client registration** still needs a bounded, expiring [client registry](../ara-core/src/ara/core/a2ui/client_catalog.py) because several interfaces can share a thread. The compact manifest also communicates renderer subsets and terminal fidelity. Retire the compact custom schema path once the [web extension](stock-ticker.mjs) and terminal extensions can publish inline catalogs with equivalent bindings, examples and search metadata.

## What should Ara own?

1. **Keep MCP portable.** [Workbench](../ara-mcp/src/ara/mcp/workbench.py) should run on FastMCP alone. The [Pydantic AI MCP client](https://ai.pydantic.dev/mcp/client/) supplies transport and client operations. Ara's [integration tests](../ara-core/tests/test_mcp_shims.py) cover the additional agent behavior required to retire each bridge — push-based task completion and wakeups, AskUser elicitation, agent-visible resources and prompts, and skill discovery. Preserve suspended provider tool calls so Pydantic AI owns execution and approval.
2. **Share Canvas confirmations.** Web threads, bot boards and desktop now use [one request builder and response decoder](../ara-ui/src/protocol/surfaceActions.ts). Each client owns its transport and navigation. The [web](../ara-web/src/lib/stores/canvasConfirmation.test.ts) and [desktop](../ara-app/tests/surfaceActions.test.ts) tests cover edited forms, stale tokens and malformed replies.
3. **Limit private AG-UI dependencies.** One [adapter](../ara-core/src/ara/_shims/ag_ui.py) supplies media conversion and message identity to attachments, history snapshots and prompt withdrawal. The [session properties](../ara-core/tests/test_sessions_properties.py) check media types, identifiers and stable snapshot IDs. Keep [A2UI client capability discovery](../ara-core/src/ara/core/a2ui/client_catalog.py) explicit so each client can advertise what it renders.
