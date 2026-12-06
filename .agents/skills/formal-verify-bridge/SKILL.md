---
name: formal-verify-bridge
description: Verify FastMCPToolBridge and the Claude and Antigravity tool handoff when changing prompt lifecycle, call matching, FastMCP HTTP admission, provider queues, cancellation, or shutdown.
---

# Verify the agentic tool bridge

From the repository root, run:

```sh
./verification/run-tla.sh mcp_bridge
uv run pytest -q ara-core/tests/test_mcp_bridge.py ara-core/tests/test_providers.py
```

TLC checks all four safety invariants and built-in deadlock detection in a single traversal (last verified: **327,872 generated / 124,268 distinct states, depth 36, 1.63 s, exit 0**). Use external `/statechart` with [view.mjs](../../../verification/tla/mcp_bridge/view.mjs) for plain-English diagrams and shortest counterexample traces. See [verification/README.md](../../../verification/README.md#fastmcp-tool-bridge) for baseline counterexamples, live replays, and mutation results.

## Properties

| Check | Promise and user impact |
| --- | --- |
| `NoCrossTurnResultLeak` | A tool result belongs to the HTTP request's prompt and cannot be returned after admission is revoked. Otherwise output from a failed prompt can leak into the next prompt. |
| `NoStuckHandlerAfterStopOrCancel` | Revoking a prompt resolves existing futures and prevents late HTTP handlers from adding new waiters. Otherwise a backend can hang indefinitely or leave a request running after shutdown. |
| `MatchedToolDelivery` | A successful HTTP response carries its own call's result, and an active delivered result remains available until the matching handler receives it. Otherwise concurrent same-name tools can swap output or lose a return. |
| `NoToolLeakAcrossReset` | Reset returns with closed admission, no pending results or waiters, and an empty provider step queue after joining the previous task. Otherwise stale state can resume in a replacement prompt. |
| TLC deadlock check | Every nonterminal state has an enabled transition. Explicit `TerminalStutter` represents a completed bounded run. |

## Coverage and synchronization

Synced to commit `fd9a7ff` of the provider bridge modules.

| Actor | Covered boundaries |
| --- | --- |
| [FastMCPToolBridge](../../../ara-core/src/ara/providers/_mcp_bridge.py#L115) | Server readiness and stop, authenticated HTTP ingress capturing `_http_turn`, canonical tool-argument matching, future await, synchronous delivery, and prompt revocation. |
| [BridgedAgentModel](../../../ara-core/src/ara/providers/_bridged_model.py#L16) | Shared `request()`, `request_stream()` abandoned-stream reset (`if not completed: await self._session.reset()`), and `__aexit__()` teardown for bridged agentic providers. |
| [Claude session](../../../ara-core/src/ara/providers/claude/model.py#L234) | SDK connect and query, assistant tool batches, prompt completion/failure, consumer queue await, and reset joining the pump before disconnect and bridge stop. |
| [Antigravity session](../../../ara-core/src/ara/providers/google_ai/session.py) ([model.py](../../../ara-core/src/ara/providers/google_ai/model.py), [events.py](../../../ara-core/src/ara/providers/google_ai/events.py)) | ACP setup, single-call `session_update` callbacks, consumer queue await, prompt completion/failure, concurrent-run step lock guarding suspended tool turns, and shielded reset joining the prompt task before closing the connection and bridge while preserving caller cancellation. |
| [Provider tool return serialization](../../../ara-core/src/ara/providers/_common.py#L38) | Preserves Pydantic AI `tool_call_id`, `tool_name`, and `is_error` while keeping all tool execution inside Pydantic AI. |

- **Model & regression tests:** [FastMCPBridge.tla](../../../verification/tla/mcp_bridge/FastMCPBridge.tla) and [test_mcp_bridge.py](../../../ara-core/tests/test_mcp_bridge.py).

## Scope and omissions

- **Bounds:** one model owner and one backend (`"claude"` or `"acp"`) per run across two prompts, with up to two same-name calls in prompt 1 (distinct argument keys) and one call in prompt 2 (reusing a prompt-1 argument key). Both orders of HTTP admission and tool return delivery are explored.
- **Protocol boundary:** Backend notifications expose a provider call ID, while the FastMCP HTTP handler sees only tool name and canonical arguments. The bridge rejects duplicate `(tool_name, canonical_args)` keys once overlap is observable; proving pairing when two identical-key calls remain indistinguishable until after the first HTTP response requires a call ID shared across both protocols.
- **Omitted:** concurrent use of one model session by multiple owners, repeated cancellation inside teardown, backend binaries, OS socket scheduling, `sync_tools` schema changes mid-call, and general temporal fairness. Assumes a cleanly completed prompt emits no further notifications or HTTP calls after the next prompt begins.

## Maintenance

Follow [maintain-formal-verification-skill](../maintain-formal-verification-skill/SKILL.md) after touching covered code:

1. Diff the covered provider files from the sync revision and audit all writers of `_turn`, `_http_turn`, `_BridgeTurn.calls`/`keys_by_id`, provider step queues, `_turn_in_progress`, and `_needs_reconnect`.
2. Keep each action in [FastMCPBridge.tla](../../../verification/tla/mcp_bridge/FastMCPBridge.tla) tied to its real suspension boundary (and keep `sourceLines` in [view.mjs](../../../verification/tla/mcp_bridge/view.mjs) non-exported so `/statechart` only sees valid view exports, handling TLA+ sequences as 1-indexed objects).
3. Replay any failing trace against the real session or loopback FastMCP server with event gates. Fix impossible steps as model drift; report reproducible traces as product bugs.
4. Mutate each passing invariant and the deadlock check in a temporary copy outside the repo, confirm each fails as expected, restore, rerun `./verification/run-tla.sh mcp_bridge`, and advance the sync revision.
