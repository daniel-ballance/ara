# Which parts of Ara still need adapters?

Dependency review 2026-12-12, Python 3.15.2. Start with the [reference examples](README.md) for a working example of the boundaries below.

**Keep Pydantic AI and Harness on the locked pair for now.** The lockfile uses Pydantic AI Slim 2.77.0, Harness 0.77.0 and FastMCP 4.2.9 with matching Slim, Tasks and Events packages. The A2UI agent SDK and core remain at 0.14.1 and 0.9.0 respectively.

## Reproduce the dependency checks

[The probe](../scripts/deps/test-upstream.sh) exports committed HEAD to a temporary directory, resolves the requested packages, runs Workbench and exercises the Python MCP, agent spec, import, Canvas and A2UI tests. Local edits are excluded. Run `make check` before adopting an upgrade.

```bash
scripts/deps/test-upstream.sh
scripts/deps/test-upstream.sh fastmcp==4.2.6
scripts/deps/test-upstream.sh fastmcp==4.2.9
scripts/deps/test-upstream.sh a2ui-agent-sdk==0.14.1
scripts/deps/test-upstream.sh fastmcp==4.2.8 a2ui-agent-sdk==0.14.1
```

| Candidate | Before audit | Original probe result |
|---|---|---|
| [FastMCP 4.2.6](https://pypi.org/pypi/fastmcp/4.2.6/json) | 4.2.7 | Minimum tested release with the Events extra. Workbench and 234 tests passed. |
| [FastMCP 4.2.8](https://pypi.org/project/fastmcp/4.2.8/) | 4.2.7 | Slim, Tasks and Events moved together. Workbench and 234 tests passed. |
| [A2UI agent SDK 0.14.1](https://pypi.org/project/a2ui-agent-sdk/0.14.1/) and core 0.9.0 | 0.13.0 and 0.8.0 | Workbench and 234 tests passed, both alone and with FastMCP 4.2.8. |
| [Pydantic AI Slim 2.80.0](https://pypi.org/pypi/pydantic-ai-slim/2.80.0/json) and [Harness 0.80.0](https://pypi.org/project/pydantic-ai-harness/0.80.0/) | 2.77.0 and 0.77.0 | The resolver rejects this pair with Events enabled. |

MCP 2.3.0 and AG-UI Protocol 1.0.0 stayed fixed. The candidate checks cover Python integrations. Client builds and the full suite ran on the locked stack.

The resolver rejected every matching Slim and Harness pair from 2.78.0/0.78.0 through 2.81.0/0.81.0. Reproduce the latest conflict with the following command.

```bash
scripts/deps/test-upstream.sh pydantic-ai-slim==2.81.0 pydantic-ai-harness==0.81.0
```

The Pydantic AI MCP extra requires `fastmcp-slim<4.2.6` in all four releases. FastMCP pins its matching Slim version. With Ara's previous minimum, uv selected [FastMCP 4.2.5](https://pypi.org/pypi/fastmcp/4.2.5/json), warned about the missing Events extra and completed installation. Importing Workbench then failed on `fastmcp_events`. Both the standalone server and Ara's MCP extra now require at least 4.2.6.

## What can be removed?

Run `make shims` to locate adapters. To check native behavior, drop one entry from the [YAML capability registry](../ara-core/src/ara/_shims/main/__init__.py) in a disposable checkout and run the relevant tests **in that checkout**. The probe above always starts from committed code.

| Capability | Evidence and removal criterion |
|---|---|
| DynamicWorkflow | Harness 0.80 added an argument to the private child runner. Ara now delegates execution to Harness through [WrapperToolset](../ara-core/src/ara/_shims/main/dynamic_workflow.py). Keep YAML construction and per-call workspace policy until native runs pass the [isolation and cancellation tests](../ara-core/tests/test_workflow_workspace.py) and the streaming workflow in [test_agent_spec.py](../ara-core/tests/test_agent_spec.py). |
| CDPBrowser | First removal candidate after a compatible Harness upgrade. Entering the native deferred toolset with a nonexistent Chrome path raised `FileNotFoundError` on 0.77 and succeeded on 0.80. The 0.80 streaming test also passed with the adapter removed. Check startup without Chrome and first-use behavior before deletion. |
| RepairToolArguments | Harness 0.80 exports a spec-loadable class, but resolving it eagerly imported `json_repair`. Keep until [the first-run import test](../ara-core/tests/test_import_boundaries.py) passes with the native class. |
| CodeMode | Native 0.77 and 0.80 both exposed `read_tool_result` inside `run_code` despite FileSystem providing `read_file`. Keep the filter until the tool catalog and spill test passes. Ara now imports `RunContext` from the public API. |

A separate spec-only experiment on the incompatible pair exposed a second migration step. Rename `CurrentTime` to `AnnounceCurrentTime` in the five [bundled profiles](../ara-core/src/ara/agents/) when upgrading. With that scratch edit and the new workflow wrapper, all 45 agent spec, binding and workspace tests passed. The shipped profiles still target Harness 0.77.

The remaining registry entries need behavior checks before removal. These are findings from code review.

- **Advisor, FileUnderstanding, ModelFallback and SubAgents** need Ara provider resolution and nested model settings. SubAgents also builds task controls. Exercise custom providers and child permissions before switching to native YAML.
- **Memory and Skills** construct artifact scanners. Skills also resolves local directories and bundled content. Check both workspace and package discovery.
- **CompactOnRequest, FallbackCompaction and ConversationSearch** turn YAML into live strategies and history sources. Verify a nested fallback and a persisted-history lookup. Successful parsing alone misses these behaviors.

## Where can the renderer integration get simpler?

- **Catalog selection** belongs to the [A2UI SDK resolver](../ara-core/src/ara/core/a2ui/negotiation.py). It orders registered and inline catalogs. Ara selects a default that covers the current surface and keeps its ID for subsequent edits. Discovery and validation use the same inline schema.
- **Component discovery** starts with the [interface catalogs](../ara-ui/src/ara/ui_catalog/). The client supplies descriptions, keywords, constraints and examples. [Core](../ara-core/src/ara/core/a2ui_catalog.py) searches those declarations and projects their schemas into tool results. The generic agent prompt contains no visualization menu.
- **Client registration** still needs a bounded, expiring [client registry](../ara-core/src/ara/core/a2ui/client_catalog.py) because several interfaces can share a thread. The compact manifest also communicates renderer subsets and terminal fidelity. Retire the compact custom schema path once the [web extension](stock-ticker.mjs) and terminal extensions can publish inline catalogs with equivalent bindings, examples and search metadata.

## What should Ara own?

1. **Keep MCP portable.** [Workbench](../ara-mcp/src/ara/mcp/workbench.py) should run on FastMCP alone. The [Pydantic AI MCP client](https://ai.pydantic.dev/mcp/client/) supplies transport and client operations. Ara's [integration tests](../ara-core/tests/test_mcp_shims.py) cover the additional agent behavior required to retire each bridge — push-based task completion and wakeups, AskUser elicitation, agent-visible resources and prompts, and skill discovery. Preserve suspended provider tool calls so Pydantic AI owns execution and approval.
2. **Share Canvas confirmations.** Web threads, bot boards and desktop now use [one request builder and response decoder](../ara-ui/src/protocol/surfaceActions.ts). Each client owns its transport and navigation. The [web](../ara-web/src/lib/stores/canvasConfirmation.test.ts) and [desktop](../ara-app/tests/surfaceActions.test.ts) tests cover edited forms, stale tokens and malformed replies.
3. **Limit private AG-UI dependencies.** Put the private conversions in [attachments](../ara-core/src/ara/core/attachments.py), [history snapshots](../ara-core/src/ara/core/session_transforms.py) and [prompt withdrawal](../ara-core/src/ara/core/runtime/agui.py) behind one adapter. Test attachment round trips and stable message IDs. Keep [A2UI client capability discovery](../ara-core/src/ara/core/a2ui/client_catalog.py) explicit so each client can advertise what it renders.
