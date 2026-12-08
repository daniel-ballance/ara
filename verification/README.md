# Formal verification in Ara

Ara pairs two lightweight formal verification lanes:

1. **TLA+ / TLC model checking** (`verification/tla/`) for async lifecycle and concurrency protocols.
2. **Property-based testing** (`hypothesis` in Python, `fast-check` in TypeScript) for pure session, persistence, JSON Patch, and AG-UI reducer invariants.

Run from the repository root with Bash:

```sh
./verification/check-sync.sh              # flag any covered source files changed since each skill's sync commit
./verification/run-tla.sh hub_workers
./verification/run-tla.sh mcp_bridge
./verification/run-tla.sh extension_reload
./verification/run-tla.sh canvas_codrive
./verification/run-tla.sh module_ops
./verification/run-tla.sh                 # all configs under verification/tla/
uv run pytest -q ara-core/tests/test_sessions_properties.py ara-core/tests/test_extensions_properties.py
(cd ara-web && npm test -- src/lib/stores/reducer.property.test.ts src/lib/threadLifecycle.property.test.ts)
```

`run-tla.sh` uses one TLC worker, fingerprint polynomial 0, seed 0, and a temporary working directory. Every config pairs with a same-named TLA+ module, enables built-in deadlock checking alongside safety invariants, and exits nonzero on any finding. It pins [TLA+ tools release v1.7.4](https://github.com/tlaplus/tlaplus/releases/tag/v1.7.4) (TLC 2.19, revision `5a47802`), uses Java on `PATH` (or Temurin `21.0.8+9` via `mise`), caches the JAR under `${XDG_CACHE_HOME:-$HOME/.cache}/ara-tla`, and verifies its SHA-256 on every run.

## ProjectHub worker lifecycle

- **Skill:** [formal-verify-hub](../.agents/skills/formal-verify-hub/SKILL.md)
- **Model & view:** [HubWorkers.tla](tla/hub_workers/HubWorkers.tla), [HubWorkers.cfg](tla/hub_workers/HubWorkers.cfg), [view.mjs](tla/hub_workers/view.mjs)
- **Covered code & tests:** [hub.py](../ara-core/src/ara/core/hub.py), [http/middleware.py](../ara-core/src/ara/core/http/middleware.py), [http/routes_runtime.py](../ara-core/src/ara/core/http/routes_runtime.py), [test_hub_projects.py](../ara-core/tests/test_hub_projects.py), [test_hub_idle_spindown.py](../ara-core/tests/test_hub_idle_spindown.py)

The idle-drain model passes eight safety invariants and TLC deadlock checking with **334,538** generated states, **101,274** distinct states, and depth **25**. The four added invariants cover preserving active leases, refusing child-busy drain, guarding admission during drain, and passive subscriptions leaving a sleeping worker asleep. Each rejected its broken transition in an isolated mutation check. Live idle-drain and SSE boundary tests exercise those transitions against the Hub and worker routes. [test_hub_idle_spindown.py](../ara-core/tests/test_hub_idle_spindown.py)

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
- **Harnesses:** [test_sessions_properties.py](../ara-core/tests/test_sessions_properties.py) (11 Hypothesis properties) and [test_canvas.py](../ara-core/tests/test_canvas.py) (6 Hypothesis properties), with [Canvas persistence acceptance tests](../ara-core/tests/test_canvas_persistence.py). [reducer.property.test.ts](../ara-web/src/lib/stores/reducer.property.test.ts) (26 `fast-check` properties across 35 tests) and [threadLifecycle.property.test.ts](../ara-web/src/lib/threadLifecycle.property.test.ts) (10 `fast-check` properties, ~70 ms; 3/3 scratch mutations caught: allowing attention-demanding snooze, allowing pinned auto-settle, and duplicating working rows into inbox).
- **Covered code:** [sessions.py](../ara-core/src/ara/core/sessions.py), [session_transforms.py](../ara-core/src/ara/core/session_transforms.py), [runtime/session_ops.py](../ara-core/src/ara/core/runtime/session_ops.py), [runtime/surface_actions.py](../ara-core/src/ara/core/runtime/surface_actions.py), [canvas/](../ara-core/src/ara/core/canvas/) (`state.py`, `surfaces.py`, `layout.py`, `lifecycle.py`), [reducer.ts](../ara-web/src/lib/stores/reducer.ts), [canvasReducer.ts](../ara-web/src/lib/stores/canvasReducer.ts), [wireHistory.ts](../ara-web/src/lib/stores/wireHistory.ts), [thread.svelte.ts](../ara-web/src/lib/stores/thread.svelte.ts), [threadLifecycle.ts](../ara-web/src/lib/threadLifecycle.ts)

| Canvas coverage | Properties |
| --- | --- |
| Python state and projections | Frozen inline cards, Canvas layout permutation and one-way promotion, extension ownership, safe JSON data models, bounded manifest lines, and exact content and membership across early forks, forks of forks, and post-compaction rebases. |
| Web reducer and hydration | Idempotent commits, gaps that survive stale and failed fetches, local draft preservation with server precedence on changed paths, safe metadata decoding with command prefixes and delimiters, and thread reset of revisions, layouts, records, gaps, and drafts. |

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

The original eight scratch mutations failed their targeted properties. Seven Canvas mutations also failed in isolated copies. Python mutations bypassed nested key validation, restored a future checkpoint fallback, and emitted unsanitized manifest tokens. Web mutations dropped pending gaps, replaced drafts with the server model, rejected escaped prompt delimiters, and leaked draft state through a thread reset.

## FastMCP tool bridge

- **Skill:** [formal-verify-bridge](../.agents/skills/formal-verify-bridge/SKILL.md)
- **Model & view:** [FastMCPBridge.tla](tla/mcp_bridge/FastMCPBridge.tla), [FastMCPBridge.cfg](tla/mcp_bridge/FastMCPBridge.cfg), [view.mjs](tla/mcp_bridge/view.mjs)
- **Covered code & tests:** [_mcp_bridge.py](../ara-core/src/ara/providers/_mcp_bridge.py), [_bridged_model.py](../ara-core/src/ara/providers/_bridged_model.py), [_common.py](../ara-core/src/ara/providers/_common.py), [claude/model.py](../ara-core/src/ara/providers/claude/model.py), [google_ai/model.py](../ara-core/src/ara/providers/google_ai/model.py), [test_mcp_bridge.py](../ara-core/tests/test_mcp_bridge.py)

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

## Extension reload and generation lifecycle

- **Skill:** [formal-verify-extensions](../.agents/skills/formal-verify-extensions/SKILL.md)
- **Model & view:** [ExtensionReload.tla](tla/extension_reload/ExtensionReload.tla), [ExtensionReload.cfg](tla/extension_reload/ExtensionReload.cfg), [view.mjs](tla/extension_reload/view.mjs)
- **Covered code & tests:** [session.py](../ara-core/src/ara/core/session.py), [runtime/](../ara-core/src/ara/core/runtime/) (`reload.py`, `host.py`, `canvas_service.py`, `surface_actions.py`, `turn.py`), [plugins/](../ara-core/src/ara/core/plugins/) (`lifespan.py`, `generation.py`, `registry.py`), [canvas/](../ara-core/src/ara/core/canvas/) (`state.py`, `lifecycle.py`), [a2ui/](../ara-core/src/ara/core/a2ui/) (`validation.py`, `canvas_capability.py`), [themes.py](../ara-core/src/ara/themes.py), [settings.py](../ara-core/src/ara/settings.py), [test_extension_reload_verification.py](../ara-core/tests/test_extension_reload_verification.py), [test_extensions_properties.py](../ara-core/tests/test_extensions_properties.py) (6 Hypothesis properties and 5 gated lifecycle tests)

The reconciled model at `c1bf059` passes **seven safety invariants and deadlock checking** in **1 s**. TLC generated **346,136** states, found **70,436** distinct states, exhausted the queue, and reached depth **21**. The parent branch revision `c530aac` generated 198,065 states and found 51,277 distinct states at depth 20.

| Check | Baseline (`03bc335`) | Reconciled (`46cb563`) | Baseline live-replay finding |
| --- | --- | --- | --- |
| `NoActiveLifespanStopped` | Fails (12) | Passes (0) | Gen 2 (refcount 0) warmly reused `shared` v1 from leased Gen 1; Reload 2 retired Gen 2 with a static `keep_ids` snapshot and stopped `shared` v1 while Gen 1 still held its lease. |
| `NoOrphanLifespanAfterClose` | Fails (12) | Passes (0) | `aclose()` did not close admission or cancel/join in-flight `start()` / `request_reload()` tasks, returning while a lifespan was still starting and leaving a live orphan handle. |
| `NoDoubleStartOnSameExtension` | Fails (12) | Passes (0) | Concurrent `start()` and `request_reload()` started lifespans without coordinating `_inflight_generations`, and `_start_generation()` could start a stopped extension after `aclose()` set `_closed`. |
| `ValidHostGenerationBinding` | Fails (12) | Passes (0) | `_bind_generation_hosts()` mutated `host._generation_id` on warmly reused extensions before commit; a losing concurrent reload overwrote the winner's generation ID, causing `dispatch_action()` to fail with `409` (`LookupError`). |
| `NoLeakedRetiredLifespan` | — | Passes (0) | Once all retired generations drain and no start/reload is in flight, every non-current extension is stopped. |
| `ValidSurfaceOwnership` | — | Passes (0) | A retired host may no longer remove the replacement tile. Forks strip action bindings and reconciliation stamps only live tiles. |
| `ValidActionDispatch` | — | Passes (0) | Matching buttons on reused running extensions remain eligible during pending reconciliation. Replaced and forked tiles reject actions. |
| TLC deadlock check | Passes (0) | Passes (0) | Bounded lifecycle always reaches an enabled transition or `TerminalStutter`. |

**Additional Hypothesis finding (`test_extensions_properties.py`):** `_validate_model_surface_id()` in `a2ui.py` rejected `:` but allowed blank/whitespace-only `surface_id` strings; now rejected with `ModelRetry`.

**Fixes applied (`46cb563`):** `_schedule_generation_retire()` computes live extension references dynamically across `current`, `_retired_generations`, and `_inflight_generations` under `_reload_lock`; `_bind_generation_hosts()` updates reused hosts' `_generation_id` only upon commit; `_start_generation()` checks `self._closed` and cleans up newly started lifespans on `CancelledError`; `aclose()` sets `_closed = True`, cancels and awaits `_inflight_lifecycle_tasks` and `_bg_tasks`, and shields `LifespanHandle.stop()` against repeated `Task.cancel()`; `_validate_model_surface_id()` rejects blank IDs.

The Canvas replay uses an `asyncio.Event` gate after commit. It confirms immediate warm and replaced admission decisions, caller cancellation with reconciliation still pending, stale fork controls, retired deletion rejection, and cleanup by the active replacement. The mounted Canvas property also rejects invalid IDs and nested forbidden keys on render and update. Bypassing ID validation in a scratch copy falsified that property.

| Isolated TLC mutation | Detection | Distinct states | Exit |
| --- | --- | ---: | ---: |
| Consider only the current generation when retiring | `NoActiveLifespanStopped` | 15,186 | 12 |
| Shut down only the current extension | `NoOrphanLifespanAfterClose` | 3,606 | 12 |
| Warmly reuse a starting extension | `NoDoubleStartOnSameExtension` | 40 | 12 |
| Mutate the host generation before reload commit | `ValidHostGenerationBinding` | 7,885 | 12 |
| Skip loser cleanup | `NoLeakedRetiredLifespan` | 10,613 | 12 |
| Allow a retired host to delete a tile | `ValidSurfaceOwnership` | 738 | 12 |
| Skip post-commit reconciliation | `ValidSurfaceOwnership` | 740 | 12 |
| Retain an extension binding when forking | `ValidSurfaceOwnership` | 125 | 12 |
| Require the current generation stamp during warm action admission | `ValidActionDispatch` | 758 | 12 |
| Accept actions from a replaced but still-running extension | `ValidActionDispatch` | 1,627 | 12 |
| Disable shutdown completion | Deadlock | 16 | 11 |

## Canvas co-driving and templates

The Canvas model checks seven safety invariants and deadlock detection. TLC generated **2,336,025 states** and found **1,044,908 distinct states** at depth **19**. The model covers two clients and two admissions on one shared path. It carries content revision, trust, generation, arguments, and expiry through confirmation admission. Explicit and token-only submissions execute the approved arguments. Cancellation before a result commit clears owned loading. Cancellation delivered after the result write preserves completed activity. A newer invocation owns the shared output and loading paths. [CanvasCoDrive.tla](tla/canvas_codrive/CanvasCoDrive.tla), [CanvasCoDrive.cfg](tla/canvas_codrive/CanvasCoDrive.cfg), [view.mjs](tla/canvas_codrive/view.mjs)

| Isolated mutation | Check that failed | Distinct states |
| --- | --- | ---: |
| Leave the admitted token pending | `SingleUse` | 171 |
| Bypass expiry, revision, trust, generation, or submitted argument checks | `ScopedApproval` | 192, 178, 183, 640, 46 |
| Execute an argument other than the stored value | `ScopedApproval` | 45 |
| Admit a dismissed tile or invoke the replacement generation | `PinnedLiveAdmission` | 194, 609 |
| Publish success after pre-commit cancellation | `NoCancelledEffects` | 177 |
| Replace completed activity with cancellation after the result commit | `CommittedOutcomePublishesCompletion` | 617 |
| Let a stale completion overwrite the latest result | `NoStaleOutcome` | 4,809 |
| Clear a newer call's loading flag during cancellation | `LoadingOwnedByLatest` | 4,810 |
| Remove the terminal stutter | TLC deadlock check | 43 |

TLC returned 12 for each safety mutation and 11 for the deadlock mutation. Eleven isolated Python mutations failed the new regressions for pinned arguments, stale dispatch, action context trust during edits and template application, commit marking, activity expiry, export provenance, descriptor cleanup, invalid template handling, and telemetry provider shutdown. The gated replays pause real in-process FastMCP calls during lookup, invocation, and sidecar persistence. They cover terminal activity across multiple mirrored tiles and verify that shutdown drains leased calls before stopping the generation. The property suites also cover focus and activity expiry, pointer assignments and deletions, provenance, scope-safe storage, and transactional template application. [test_canvas_codrive_replay.py](../ara-core/tests/test_canvas_codrive_replay.py), [test_canvas_codrive_properties.py](../ara-core/tests/test_canvas_codrive_properties.py), [test_canvas_template_properties.py](../ara-core/tests/test_canvas_template_properties.py), [test_canvas_template_storage.py](../ara-core/tests/test_canvas_template_storage.py), [test_telemetry.py](../ara-core/tests/test_telemetry.py)

## Module operational safety

- **Skill:** [formal-verify-module-ops](../.agents/skills/formal-verify-module-ops/SKILL.md)
- **Model & view:** [ModuleOps.tla](tla/module_ops/ModuleOps.tla), [ModuleOps.cfg](tla/module_ops/ModuleOps.cfg), [view.mjs](tla/module_ops/view.mjs)
- **Covered code & tests:** [modules/](../ara-core/src/ara/core/modules/) (`state.py`, `page_state.py`, `policy.py`, `reactive.py`, `audit.py`), [http/canvas_modules.py](../ara-core/src/ara/core/http/canvas_modules.py), [runtime/canvas_codrive.py](../ara-core/src/ara/core/runtime/canvas_codrive.py), [a2ui/operational_components.py](../ara-core/src/ara/core/a2ui/operational_components.py), [test_phase2_guarded_ops.py](../ara-core/tests/test_phase2_guarded_ops.py), [test_phase2_properties.py](../ara-core/tests/test_phase2_properties.py), [test_mvp_hardening.py](../ara-core/tests/test_mvp_hardening.py), [test_mcp_guarded_writes.py](../ara-mcp/tests/test_mcp_guarded_writes.py)

TLC checks six safety invariants (`ScopeIsolation`, `PreviewBoundExecution`, `NoTaintedSilentWrite`, `NoAutomaticCascade`, `SubscriptionLifecycle`, `ObserveNeverMutates`) plus `TypeOK` and deadlock checking across **7,313,905 generated states** and **702,648 distinct states** at depth **20** (including downward-only `autonomyCeiling` and bounded CodeMode agent MCP write approval / observe-downgrade re-admission). Isolated `/tmp` mutations bypassing `autonomyCeiling`, dropping the `observe` re-check on agent approval re-admission, or bypassing live `plan_digest` upstream-revision verification immediately fail TLC (exit 12) with `ObserveNeverMutates` and `PreviewBoundExecution` violations.

## Coverage and synchronization

Track Canvas admission and outcomes in [codrive/execution.py](../ara-core/src/ara/core/codrive/execution.py), [codrive/outcomes.py](../ara-core/src/ara/core/codrive/outcomes.py), and [codrive/mirroring.py](../ara-core/src/ara/core/codrive/mirroring.py). The generation lease and observer termination paths live in [runtime/reload.py](../ara-core/src/ara/core/runtime/reload.py), [mcp_direct.py](../ara-core/src/ara/core/mcp_direct.py), and [mcp_toolset.py](../ara-core/src/ara/core/mcp_toolset.py). [formal-verify-canvas-codrive](../.agents/skills/formal-verify-canvas-codrive/SKILL.md) lists the covered files and the commands for reconciliation.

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
