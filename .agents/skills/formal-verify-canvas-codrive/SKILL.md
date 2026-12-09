---
name: formal-verify-canvas-codrive
description: Verify Canvas MCP confirmation, pinned handles, cancellation, path-level writes, viewport leases, and template provenance or storage after changes to Canvas co-driving, MCP direct dispatch, or the Canvas template library.
---

# Verify Canvas co-driving and templates

From the repository root, run:

```sh
./verification/run-tla.sh canvas_codrive
uv run pytest -q ara-core/tests/test_canvas_codrive{,_replay,_properties}.py ara-core/tests/test_canvas_template{_properties,_storage,_integration,s}.py ara-core/tests/test_query_recipes.py ara-core/tests/test_canvas_console_contracts.py
./verification/check-sync.sh
```

TLC checked **2,336,025 generated states**, **1,044,908 distinct states**, and depth **19**. Use external `/statechart` with [view.mjs](../../../verification/tla/canvas_codrive/view.mjs) to read traces. [Mutation results and code-level coverage](../../../verification/README.md#canvas-co-driving-and-templates)

## Properties

| Check | Promise |
| --- | --- |
| `SingleUse` | Two clients can race for the same token. At most one admits a call. |
| `ScopedApproval` | Expired approvals and approvals at a different content revision, trust state, generation, or argument set cannot admit a call. Execution receives the approved arguments, including redemptions that omit the client data model. |
| `PinnedLiveAdmission` | Admission requires a live tile and current generation. Once admitted, the call keeps its pinned handle through reload. |
| `NoCancelledEffects` | A call cancelled before its result commits never writes a result, publishes success, or schedules a refresh. |
| `CommittedOutcomePublishesCompletion` | If a result write commits under cancellation, its terminal activity still reports completion. |
| `NoStaleOutcome`, `LoadingOwnedByLatest` | An older completion cannot overwrite a newer result or clear loading owned by a newer call. |
| TLC deadlock check | Every bounded execution has a next transition. A quiescent closed runtime has an explicit terminal stutter. |
| Gated async replay | Real in-process FastMCP calls exercise stale and partial confirmation requests, contention, cancellation on both sides of the result commit, terminal events for multiple mirrors, generation replacement, shutdown drain, and bounded and coalesced refresh. |
| Hypothesis and storage | Pointer assignment and explicit deletes preserve keys and siblings. Static tool arguments take precedence. Model edits to mapped inputs and action context references revoke trust. Focus and activity have separate expiry windows. Template input validation stays offline, export preserves provenance, and storage stays within scope. Invalid batches leave the prior Canvas intact. |

## Coverage and synchronization

Synced to commit `5fa9d17`.

- **Admission and outcomes:** [codrive/execution.py](../../../ara-core/src/ara/core/codrive/execution.py), [codrive/policy.py](../../../ara-core/src/ara/core/codrive/policy.py), [codrive/args.py](../../../ara-core/src/ara/core/codrive/args.py), [codrive/outcomes.py](../../../ara-core/src/ara/core/codrive/outcomes.py), [codrive/mirroring.py](../../../ara-core/src/ara/core/codrive/mirroring.py).
- **Read-only Query Recipes:** [recipes/spec.py](../../../ara-core/src/ara/core/recipes/spec.py), [recipes/runtime.py](../../../ara-core/src/ara/core/recipes/runtime.py), [recipes/executor.py](../../../ara-core/src/ara/core/recipes/executor.py).
- **MCP pin and cancellation:** [mcp_direct.py](../../../ara-core/src/ara/core/mcp_direct.py), [mcp_connection.py](../../../ara-core/src/ara/core/mcp_connection.py), [mcp_toolset.py](../../../ara-core/src/ara/core/mcp_toolset.py), [runtime/reload.py](../../../ara-core/src/ara/core/runtime/reload.py), [session.py](../../../ara-core/src/ara/core/session.py) (direct call drain before generation shutdown).
- **Canvas state and wire:** [canvas/pointers.py](../../../ara-core/src/ara/core/canvas/pointers.py), [canvas/data_patch.py](../../../ara-core/src/ara/core/canvas/data_patch.py), [canvas/binding_spec.py](../../../ara-core/src/ara/core/canvas/binding_spec.py), [canvas/surfaces.py](../../../ara-core/src/ara/core/canvas/surfaces.py), [canvas_presence.py](../../../ara-core/src/ara/core/canvas_presence.py), [runtime/canvas_service.py](../../../ara-core/src/ara/core/runtime/canvas_service.py), [runtime/surface_actions.py](../../../ara-core/src/ara/core/runtime/surface_actions.py), [http/canvas_actions.py](../../../ara-core/src/ara/core/http/canvas_actions.py).
- **Template trust, parsing, storage, and apply:** [runtime/template_service.py](../../../ara-core/src/ara/core/runtime/template_service.py), [canvas/templates_apply.py](../../../ara-core/src/ara/core/canvas/templates_apply.py), [template_library/spec.py](../../../ara-core/src/ara/core/template_library/spec.py), [template_library/files.py](../../../ara-core/src/ara/core/template_library/files.py), [template_library/storage.py](../../../ara-core/src/ara/core/template_library/storage.py), [template_library/validation.py](../../../ara-core/src/ara/core/template_library/validation.py), [template_library/resolution.py](../../../ara-core/src/ara/core/template_library/resolution.py), [template_library/export.py](../../../ara-core/src/ara/core/template_library/export.py), [http/canvas_templates.py](../../../ara-core/src/ara/core/http/canvas_templates.py).

- **CoDriver, frozen exports, and Live Module schema drift:** [runtime/codriver.py](../../../ara-core/src/ara/core/runtime/codriver.py), [test_canvas_console_contracts.py](../../../ara-core/tests/test_canvas_console_contracts.py), and [test_mvp_hardening.py](../../../ara-core/tests/test_mvp_hardening.py). A run mirrors matching module bindings through activity only. Snapshot exports keep display data and render action controls as static content. Loading rejects executable bindings, recipes, and handlers. Live Module saves pin per-source `schema_digest` fingerprints and `required_components`, surfacing structured `schema_drift` and `missing_tool` diagnostics on mount/refresh. Agent MCP calls enforce `ToolPolicy` confirm/deny, speculation opt-outs, and `AuditLedger` parity without altering the direct Canvas binding path.

## Bounds and omissions

- TLC models two clients racing for two single-use nonces, one tile and shared output path, two calls, two explicit argument values or redemption with pinned arguments, one revision change, one trust revocation, one expiry tick and one generation change. It abstracts the remaining scope identifiers as constant. It distinguishes pre-commit cancellation from cancellation propagated after the result commit. The commit and terminal activity transitions are consecutive. The model closes a quiescent runtime.
- TLC abstracts cryptographic entropy, store eviction, array structure, multiple output paths, unadmitted server failures, and filesystem operations. The Python checks cover those data and storage boundaries separately. Cryptographic randomness comes from Python's `secrets` module.
- Presence properties use 50 deterministic histories of up to 35 reports, leaves, and clock advances. The reference model tracks separate lease and event expiry plus per-thread and per-client eviction.
- Gated async tests use real in-process FastMCP dispatch. They cover cancellation during execution and during sidecar persistence, plus a real generation replacement and shutdown while the old handle is leased.

## Maintenance

Follow [maintain-formal-verification-skill](../maintain-formal-verification-skill/SKILL.md). Check the lock and await boundaries in `execute_human_binding`, `resolve_mcp_tool_for_canvas`, and `apply_binding_outcome`. Replay new counterexamples at those boundaries with event gates. Mutate a temporary model or source copy after changing a guard, confirm the associated check fails, then rerun the checked-in implementation.
