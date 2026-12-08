---
name: formal-verify-module-ops
description: Verify persistent Module scopes, per-view PageState isolation and taint tracking, preview-bound guarded execution, visibility-gated subscriptions, and observe/assist autonomy policy after changes to ara-core/src/ara/core/modules/ or http/canvas_modules.py.
---

# Verify Module Operational Safety

From the repository root, run:

```sh
./verification/run-tla.sh module_ops
uv run pytest -q ara-core/tests/test_phase2_guarded_ops.py ara-core/tests/test_phase2_properties.py ara-core/tests/test_phase4_ops.py ara-core/tests/test_mvp_hardening.py ara-mcp/tests/test_mcp_guarded_writes.py ara-mcp/tests/test_mcp_fleet.py ara-core/tests/test_canvas_console_contracts.py
./verification/check-sync.sh
```

TLC checked **7,313,905 generated states**, **702,648 distinct states**, and depth **20**. Use external `/statechart` with [view.mjs](../../../verification/tla/module_ops/view.mjs) to read traces. [Mutation results and code-level coverage](../../../verification/README.md#module-operational-safety)

## Properties

| Check | Promise |
| --- | --- |
| `ScopeIsolation` | Per-view `PageState` selections and revisions stay strictly isolated across windows sharing a module scope; model writes can only target `/agent/*` and never mutate human `/selection` or `/activeRecord`. |
| `PreviewBoundExecution` | Every guarded mutation requires explicit confirmation matching both the previewed selection (`page_rev`) and live upstream state/revision (`plan_digest`). Changed selection or upstream drift fails closed with zero mutation. |
| `NoTaintedSilentWrite` | Any mutating binding reading model-written `@page/agent/*` state cannot execute without explicit operator confirmation, even on a trusted template. |
| `NoAutomaticCascade` | Reactive `on_change` and `subscribe_on` bindings are strictly read-only and never write back to `PageState` or trigger mutations. |
| `SubscriptionLifecycle` | Unmounted or closed scopes drop subscription refcounts to zero with no orphan dirty flags or refresh tasks; unseen pages never run background refreshes and flush cleanly on focus with at most 1 running + 1 pending refresh. |
| `ObserveNeverMutates` | In `observe` mode (or under an `observe` host/manifest `autonomyCeiling`), mutating and destructive tools are hidden from agents and rejected at both `PersistentMCPToolset` and Canvas admission chokepoints — including downgrades between preview/approval prompt and redemption/re-admission. |
| TLC deadlock check | Every bounded execution has an enabled transition or reaches `TerminalStutter` once closed. |
| Hypothesis & live E2E | Property tests verify 16 KiB / depth 4 / 256-char / 500-ID `PageState` bounds, monotonic `page_rev`, delta convergence, `ToolPolicy` deny-precedence, `autonomyCeiling` clamping, `speculate=False` opt-out, `SubscriptionCoalescer` boundedness, and v1 `ThreadSurfaceState` round-trips. Real FastMCP NetBox + Kestra + Workbench tests exercise CodeMode agent MCP approval & observe downgrade race, AuditLedger parity, Pause -> Approve & Resume, changed selection, upstream drift, and visibility-gated changelog refresh. |

## Coverage and synchronization

Synced to commit `affd703`.

- **Module state, PageState, policy & reactive graph:** [modules/state.py](../../../ara-core/src/ara/core/modules/state.py), [modules/page_state.py](../../../ara-core/src/ara/core/modules/page_state.py), [modules/policy.py](../../../ara-core/src/ara/core/modules/policy.py), [modules/reactive.py](../../../ara-core/src/ara/core/modules/reactive.py).
- **Phase 4 audit ledger, transient log streams & durable triage:** [modules/audit.py](../../../ara-core/src/ara/core/modules/audit.py), [modules/log_stream.py](../../../ara-core/src/ara/core/modules/log_stream.py), [modules/triage.py](../../../ara-core/src/ara/core/modules/triage.py), [http/routes_ops.py](../../../ara-core/src/ara/core/http/routes_ops.py).
- **Module HTTP surface & runtime wiring:** [http/canvas_modules.py](../../../ara-core/src/ara/core/http/canvas_modules.py), [runtime/canvas_codrive.py](../../../ara-core/src/ara/core/runtime/canvas_codrive.py).
- **Operational A2UI schemas:** [a2ui/operational_components.py](../../../ara-core/src/ara/core/a2ui/operational_components.py).

- **Scoped CoDriver reads and activity:** [runtime/codriver.py](../../../ara-core/src/ara/core/runtime/codriver.py), [codrive/mirroring.py](../../../ara-core/src/ara/core/codrive/mirroring.py), [sessions.py](../../../ara-core/src/ara/core/sessions.py) (module sidecars), and [test_canvas_console_contracts.py](../../../ara-core/tests/test_canvas_console_contracts.py). The HTTP replay checks exact view identity and stale revision rejection at admission. It also patches PageState during a tool call and confirms the next model request sees the newer revision for that view, while keeping context and activity out of durable history.

## Bounds and omissions

- TLC models two independent views (`v1`, `v2`), two distinct selections (`s1`, `s2`), upstream revision drift (`1 -> 2`), downward-only `autonomyCeiling`, autonomy mode toggles (`observe` / `assist`), one bounded CodeMode agent MCP write approval cycle (approve, deny, observe-downgrade re-admission), per-view preview/confirm challenges, visibility-gated event arrival, focus flush, unmount, and clean close.
- Payload size/depth bounds, regex/glob rule matching, HTTP transport, and stdio BFF serialization are covered by Hypothesis (`test_phase2_properties.py`) and real FastMCP integration tests (`test_phase2_guarded_ops.py`, `test_mcp_guarded_writes.py`).

## Maintenance

Follow [maintain-formal-verification-skill](../maintain-formal-verification-skill/SKILL.md). Whenever changing `PageStateStore`, `AutonomyPolicyController`, `OnChangeController`, `SubscriptionCoalescer`, `ChangeLogCursorPoller`, or guarded preview/confirm admission, re-run `./verification/run-tla.sh module_ops` and the Phase 2 pytest suites, verify isolated mutations fail TLC, and update the sync commit.
