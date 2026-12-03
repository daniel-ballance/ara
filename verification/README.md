# Formal verification in Ara

Ara pairs two lightweight formal verification lanes:

1. **TLA+ / TLC model checking** (`verification/tla/`) for async lifecycle and concurrency protocols.
2. **Property-based testing** (`hypothesis` in Python, `fast-check` in TypeScript) for pure session, persistence, JSON Patch, and AG-UI reducer invariants.

Run from the repository root with Bash:

```sh
./verification/run-tla.sh hub_workers
./verification/run-tla.sh mcp_bridge
./verification/run-tla.sh                 # all configs under verification/tla/
uv run pytest -q ara-core/tests/test_sessions_properties.py
(cd ara-web && npm test -- src/lib/stores/reducer.property.test.ts)
```

`run-tla.sh` uses one TLC worker, fingerprint polynomial 0, seed 0, and a temporary working directory. Every config pairs with a same-named TLA+ module, enables built-in deadlock checking alongside safety invariants, and exits nonzero on any finding. It pins [TLA+ tools release v1.7.4](https://github.com/tlaplus/tlaplus/releases/tag/v1.7.4) (TLC 2.19, revision `5a47802`), uses Java on `PATH` (or Temurin `21.0.8+9` via `mise`), caches the JAR under `${XDG_CACHE_HOME:-$HOME/.cache}/ara-tla`, and verifies its SHA-256 on every run.

## ProjectHub worker lifecycle

- **Skill:** [formal-verify-hub](../.agents/skills/formal-verify-hub/SKILL.md)
- **Model & view:** [HubWorkers.tla](tla/hub_workers/HubWorkers.tla), [HubWorkers.cfg](tla/hub_workers/HubWorkers.cfg), [view.mjs](tla/hub_workers/view.mjs)
- **Covered code & tests:** [hub.py](../ara-core/src/ara/core/hub.py), [test_hub_projects.py](../ara-core/tests/test_hub_projects.py)

The reconciled check passes all four safety invariants and TLC deadlock checking in **0.84 s** (**61,431** generated states, **21,938** distinct states, depth **23**).

| Check | Baseline (`998ac071`) | Reconciled | Baseline live-replay finding |
| --- | --- | --- | --- |
| `SingleLiveWorkerPerProject` | Fails (12) | Passes (0) | `stop_worker` popped the registry before waiting for exit; a concurrent `ensure_worker` spawned a second live child while the first was still exiting. |
| `NoOrphanAfterClose` | Fails (12) | Passes (0) | `aclose` cleared only registered workers and missed an in-flight startup or active stop reaper, returning with `http_closed=True` and a live child. |
| `NoOrphanAfterStop` | Fails (12) | Passes (0) | `stop_worker` did not take `_lock_for(project_id)`, returning empty while an in-flight startup subsequently published its worker. |
| `NoOrphanAfterCancelledSpawn` | Fails (12) | Passes (0) | `anyio.CancelScope(shield=True)` did not shield a second direct `asyncio.Task.cancel()` during `_terminate_worker`, abandoning a live untracked child. |
| TLC deadlock check | Passes (0) | Passes (0) | Nonterminal executions always have an enabled step (`TerminalStutter` models bounded completion). |

**Fixes applied:** `stop_worker` now acquires and holds `_lock_for(project_id)` through reaping; `aclose` blocks admission, cancels in-flight startups, and awaits all project stops before closing HTTP; `_finish_cleanup` defers repeated direct `Task.cancel()` deliveries until creation drain or SIGTERM->SIGKILL reaping completes.

**Mutation checks (reconciled model, isolated temp copies):** bypassing the lock during stop (`SingleLiveWorkerPerProject`, 1,410 distinct states, exit 12), skipping a contended lock on close (`NoOrphanAfterClose`, 720 distinct, exit 12), returning early on contended stop (`NoOrphanAfterStop`, 31 distinct, exit 12), abandoning reap on repeated cancel (`NoOrphanAfterCancelledSpawn`, 287 distinct, exit 12), and disabling `FinishClose` (deadlock, 219 distinct, exit 11).

## Session and AG-UI property invariants

- **Skill:** [formal-verify-invariants](../.agents/skills/formal-verify-invariants/SKILL.md)
- **Harnesses:** [test_sessions_properties.py](../ara-core/tests/test_sessions_properties.py) (11 Hypothesis properties, **1.72 s**), [reducer.property.test.ts](../ara-web/src/lib/stores/reducer.property.test.ts) (22 `fast-check` properties, **179 ms**)
- **Covered code:** [sessions.py](../ara-core/src/ara/core/sessions.py), [session.py](../ara-core/src/ara/core/session.py), [reducer.ts](../ara-web/src/lib/stores/reducer.ts), [thread.svelte.ts](../ara-web/src/lib/stores/thread.svelte.ts)

**Baseline counterexamples discovered & fixed (11 distinct bugs):**
1. Response-level retries or reused call IDs across responses left prior tool calls open after `sanitize_resumed_messages` or `slice_messages_through_turn`.
2. A prior real `ToolReturnPart` sharing a reused ID masked `close_user_cancelled_tool_calls` from relabeling a newly synthesized result (fixed by tracking original parts by identity).
3. Turn forks dropped a real tool return carried in the same `ModelRequest` as the next user prompt.
4. `messages_to_agui_snapshot` projected response-level retries as tool results and could emit duplicate snapshot IDs.
5. `_validate_session_id` stripped whitespace, accepting trailing-space IDs.
6. `SessionStore.update_meta` used `.splitlines()`, corrupting `U+2028` inside saved prompts (fixed by copying raw body bytes verbatim).
7. `applyJsonPatch` allowed reserved keys (`__proto__`, `constructor`, `prototype`) to mutate clones, threw on null ops / array metadata paths, and created parents for unsupported ops.
8. Terminal AG-UI events and `MESSAGES_SNAPSHOT` retained stale streaming cursors/buffers.
9. Implicit `TOOL_CALL_ARGS` were dropped from wire history and implicit `TOOL_CALL_END` left `activeToolId` set.
10. `accumulateUsage` threw or produced negative/non-finite totals on malformed payloads.
11. `ThreadStore` dropped streamed replies from `wireMessages` and retained a stale `hasError` flag after idle snapshot hydration.

All 8 scratch mutations on initially passing properties failed their targeted invariants as expected.

## FastMCP tool bridge

- **Skill:** [formal-verify-bridge](../.agents/skills/formal-verify-bridge/SKILL.md)
- **Model & view:** [FastMCPBridge.tla](tla/mcp_bridge/FastMCPBridge.tla), [FastMCPBridge.cfg](tla/mcp_bridge/FastMCPBridge.cfg), [view.mjs](tla/mcp_bridge/view.mjs)
- **Covered code & tests:** [_mcp_bridge.py](../ara-core/src/ara/providers/_mcp_bridge.py), [_common.py](../ara-core/src/ara/providers/_common.py), [claude/model.py](../ara-core/src/ara/providers/claude/model.py), [google_ai/model.py](../ara-core/src/ara/providers/google_ai/model.py), [test_mcp_bridge.py](../ara-core/tests/test_mcp_bridge.py)

The reconciled check passes all four safety invariants and TLC deadlock checking in **1.63 s** (**327,872** generated states, **124,268** distinct states, depth **36**). Combined with `hub_workers`, `./verification/run-tla.sh` completes in **~2.5 s**.

| Check | Baseline (`998ac071`) | Reconciled | Baseline live-replay finding |
| --- | --- | --- | --- |
| `NoCrossTurnResultLeak` | Fails (12) | Passes (0) | A failed Claude prompt left a buffered result that the next prompt's HTTP handler consumed. |
| `NoStuckHandlerAfterStopOrCancel` | Fails (12) | Passes (0) | An HTTP handler admitted just before reset registered a fresh future while reset joined the pump. |
| `MatchedToolDelivery` | Fails (12) | Passes (0) | Name-only FIFO queues delivered the result for `{"n": 1}` to a concurrent same-name call with `{"n": 2}`. |
| `NoToolLeakAcrossReset` | Fails (12) | Passes (0) | A loopback HTTP handler paused before rendezvous registered an unresolved waiter after Uvicorn stop timeout and reset returned. |
| TLC deadlock check | Passes (0) | Passes (0) | Bounded two-prompt lifecycle always reaches an enabled step or `TerminalStutter`. |

**Fixes applied:** HTTP ingress captures a per-prompt `_BridgeTurn` in a `ContextVar`; Pydantic AI returns correlate via provider `tool_call_id` mapped to `(tool_name, canonical_args)`; prompt revocation retires in-flight requests, resolves pending futures with errors, and forces provider reconnect on error/cancellation/abandoned streams; observable identical-key overlaps are explicitly rejected (full disambiguation of delayed identical calls would require a shared cross-protocol call ID).

**Mutation checks (reconciled model, isolated temp copies):** accepting prior-generation decoding (`NoCrossTurnResultLeak`, 10,053 distinct states, exit 12), letting a retired request register a waiter (`NoStuckHandlerAfterStopOrCancel`, 80 distinct, exit 12), matching by tool name alone (`MatchedToolDelivery`, 646 distinct, exit 12), keeping the provider step queue across reset (`NoToolLeakAcrossReset`, 683 distinct, exit 12), and disabling stop completion (deadlock, 20 distinct, exit 11).

## Lessons learned

- **Real suspension points beat optimistic mocks:** Existing unit tests mocked instant `Process.wait()` and in-memory tool calls, hiding every lifecycle race found above. Replaying TLA+ traces with real subprocesses/loopback HTTP and `asyncio.Event` gates immediately separated true bugs from model drift.
- **`anyio.CancelScope(shield=True)` is not enough for direct `Task.cancel()`:** Cleanup coroutines in `asyncio` need an explicit shielded join loop (`_finish_cleanup`) if repeated direct cancellations can arrive during teardown.
- **Two-lane split maximizes ROI:** TLA+ excelled on ~150–350 line concurrency protocols (`ProjectHub`, `FastMCPToolBridge`) in ~1–2 s, while Hypothesis and `fast-check` caught 11 subtle serialization/reducer bugs directly against real Python/TS code with zero model-drift overhead.
- **`/statechart` view discipline:** Keep `view.mjs` exports strictly to `state`, `step`, `group`, `colors`, and `title`, and read TLA+ sequences as 1-indexed objects (`Object.values(...)`).

## Attribution

The two formal-verification workflow skills ([create-formal-verification-skill](../.agents/skills/create-formal-verification-skill/SKILL.md) and [maintain-formal-verification-skill](../.agents/skills/maintain-formal-verification-skill/SKILL.md)) adapt pstack by Lauren Tan from [cursor/plugins](https://github.com/cursor/plugins/tree/main/pstack) under the [MIT License](https://github.com/cursor/plugins/blob/main/pstack/LICENSE).

<details>
<summary>MIT license notice for the adapted skills</summary>

Copyright (c) 2026 Lauren Tan

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

</details>
