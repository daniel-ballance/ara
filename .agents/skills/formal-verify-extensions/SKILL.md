---
name: formal-verify-extensions
description: Verify AraRuntime extension generation refcounting, hot-reload, lifespan retirement, shutdown, and extension/theme/trust/A2UI invariants when changing ara-core/src/ara/core/session.py, runtime/{reload,host,canvas_service,surface_actions,turn}.py, plugins/{lifespan,generation,registry}.py, a2ui/{validation,canvas_capability}.py, canvas/{state,lifecycle}.py, themes.py, or settings.py.
---

# Verify extension reload lifecycle and invariants

From the repository root, run:

```sh
./verification/run-tla.sh extension_reload
uv run pytest -q ara-core/tests/test_extension_reload_verification.py ara-core/tests/test_extensions_properties.py ara-core/tests/test_mcp_managed_credentials.py
```

TLC checks all seven safety invariants and built-in deadlock detection in a single traversal (last verified: **346,136 generated / 70,436 distinct states, depth 21, 1 s, exit 0**). Use external `/statechart` with [view.mjs](../../../verification/tla/extension_reload/view.mjs) for plain-English diagrams and shortest counterexample traces. See [verification/README.md](../../../verification/README.md#extension-reload-and-generation-lifecycle) for baseline counterexamples, live replays, and mutation results.

## Properties

| Check | Promise and user impact |
| --- | --- |
| `NoActiveLifespanStopped` | While an active turn/command/action holds a lease on a generation (and shutdown has not begun), its extension's lifespan remains running—even if a newer generation sharing that extension retires first. Otherwise live tool calls or MCP connections crash mid-flight. |
| `NoOrphanLifespanAfterClose` | After `aclose()` returns, every extension lifespan has stopped—including lifespans from in-flight `start()` or `request_reload()` calls. Otherwise background tasks or MCP subprocesses leak past shutdown. |
| `NoDoubleStartOnSameExtension` | Each `LoadedExtension` instance starts at most once, even across concurrent `start()`, `request_reload()`, and `aclose()` interleavings. Otherwise a second `LifespanHandle` overwrites and strands the first. |
| `ValidHostGenerationBinding` | When idle (no reload in flight and not closing), every active extension's `host._generation_id` equals the committed `currentGen`. Otherwise a losing concurrent reload causes subsequent A2UI button clicks to fail with `409 Conflict`. |
| `NoLeakedRetiredLifespan` | Once all retired generations drain and no start/reload is in flight, every non-current extension is stopped. Otherwise superseded reloads accumulate zombie lifespans. |
| `ValidSurfaceOwnership` | The current extension alone may remove its tile. A fork clears the binding and its generation stamp. After pending reconciliation finishes, each live tile belongs to the running extension in the committed generation. |
| `ValidActionDispatch` | A matching button dispatches precisely when the runtime is open and its binding belongs to the current running extension on a live tile, including before reconciliation re-stamps a reused binding. |
| TLC deadlock check | Every nonterminal state has an enabled transition. Explicit `TerminalStutter` represents a completed bounded run. |
| [test_extensions_properties.py](../../../ara-core/tests/test_extensions_properties.py) | `AraTheme` rejects invalid slugs, built-in shadowing, and non-hex CSS injection strings; `A2UICapability` rejects empty/whitespace and `:`-namespaced model surface IDs with `ModelRetry`; mounted `CanvasCapability` rejects invalid model IDs and nested forbidden data-model keys on render and update; workspace `.env` never injects protected host keys (`ARA_TRUST_*`, `ARA_NO_OVERLAY`, `ARA_CONFIG_DIR`, `ARA_SERVER_TOKEN`, `ARA_TELEMETRY`, `ARA_OTEL_*`, `OTEL_EXPORTER_OTLP_*`, `LMNR_*`, proxy/TLS env vars, `PYTHONPATH`, `UV_*`). |

## Coverage and synchronization

Synced to commit `41a0944`.

- **Extension lifecycle & shutdown:** [session.py](../../../ara-core/src/ara/core/session.py) (`AraRuntime.aclose`), [runtime/reload.py](../../../ara-core/src/ara/core/runtime/reload.py) (`ExtensionLifecycle.bind_generation_hosts`, `referenced_extension_ids`, `stop_extensions`, `start_generation`, `schedule_generation_retire`, `start`, `request_reload`, `cancel_inflight_lifecycles`, `shutdown_sweep`), [runtime/host.py](../../../ara-core/src/ara/core/runtime/host.py) (`RuntimeHost`), [runtime/turn.py](../../../ara-core/src/ara/core/runtime/turn.py) (generation `acquire`/`release`), [plugins/lifespan.py](../../../ara-core/src/ara/core/plugins/lifespan.py) (`LifespanHandle.start`/`stop`, including immediate cancel when stopping prior to `_ready` with shielded drain), [plugins/generation.py](../../../ara-core/src/ara/core/plugins/generation.py) (`PluginGeneration.acquire`/`release`/`mark_retired`/`wait_drained`), and [plugins/registry.py](../../../ara-core/src/ara/core/plugins/registry.py) (`PluginRegistry.prepare`), mapped action-by-action in [ExtensionReload.tla](../../../verification/tla/extension_reload/ExtensionReload.tla).
- **Canvas surface ownership, actions & validation:** [runtime/canvas_service.py](../../../ara-core/src/ara/core/runtime/canvas_service.py) (`commit_extension_render`/`update`/`remove`, `reconcile_surfaces_after_reload`), [runtime/surface_actions.py](../../../ara-core/src/ara/core/runtime/surface_actions.py) (`verify_action`, `dispatch_action`), [canvas/state.py](../../../ara-core/src/ara/core/canvas/state.py), [canvas/lifecycle.py](../../../ara-core/src/ara/core/canvas/lifecycle.py), [a2ui/validation.py](../../../ara-core/src/ara/core/a2ui/validation.py), [a2ui/canvas_capability.py](../../../ara-core/src/ara/core/a2ui/canvas_capability.py), [themes.py](../../../ara-core/src/ara/themes.py), and [settings.py](../../../ara-core/src/ara/settings.py).
- **Canvas MCP generation lease:** [codrive/execution.py](../../../ara-core/src/ara/core/codrive/execution.py), [mcp_direct.py](../../../ara-core/src/ara/core/mcp_direct.py), [test_canvas_codrive_replay.py](../../../ara-core/tests/test_canvas_codrive_replay.py), and [formal-verify-canvas-codrive](../formal-verify-canvas-codrive/SKILL.md). Shutdown drains human actions and automatic bindings before stopping the pinned generation.
- **Regression & property tests:** [test_extension_reload_verification.py](../../../ara-core/tests/test_extension_reload_verification.py) and [test_extensions_properties.py](../../../ara-core/tests/test_extensions_properties.py).

- **Managed MCP credentials:** [mcp_credentials.py](../../../ara-core/src/ara/core/mcp_credentials.py), [mcp_connection.py](../../../ara-core/src/ara/core/mcp_connection.py), and [test_mcp_managed_credentials.py](../../../ara-core/tests/test_mcp_managed_credentials.py). The credential revision participates in generation identity. Stdio and HTTP replays cover admission, rotation, redirect rejection, and status redaction at the transport boundary. Overlay updates merge valid entries per server, preserve other entries, and report rejections using fixed codes. The overlay remains local to its runtime. The lifecycle model starts after credential validation and represents active extension actions with matching button provenance.

## Scope and omissions

- **TLA+ bounds:** one runtime, one extension slot across up to three generations (`1..3`) and three extension instances (`e1`, `e2`, `e3`), one initial `start()`, two concurrent/sequential `request_reload()` calls (each able to warmly reuse a running extension or allocate a fresh instance, and cancel during startup), one active turn holding a generation lease, per-generation `_retire()` background tasks, one representative extension tile (issue/update, remove, fork, admission, and reconciliation), and one `aclose()`.
- **Omitted from TLA+:** multi-extension partial startup failures inside one `_start_generation()` loop (covered by `test_extensions_core.py`), lifespan stop timeouts exceeding 15 s, repeated concurrent `aclose()` calls, filesystem watching/reload listeners, general temporal fairness, thread multiplicity, wire button validation, and Canvas disk writes. Live Canvas replays cover button provenance, durable write ordering, and direct call drain during shutdown.
- **Hypothesis bounds:** Six properties at 100 deterministic examples each (`derandomize=True`). Covers slug and color fuzzing, legacy A2UI surface IDs, mounted Canvas IDs and nested data-model validation, and protected `.env` host keys. The focused lifecycle and property command passed 11 tests in 17.19 s.

## Maintenance

Follow [maintain-formal-verification-skill](../maintain-formal-verification-skill/SKILL.md) after touching covered code:

1. Diff the covered files from the sync revision and audit all writers of `_started`, `_closed`, `_retired_generations`, `_inflight_generations`, `_inflight_lifecycle_tasks`, `loaded.started`, `loaded.lifespan`, `loaded.host._generation_id`, and Canvas bindings and stale state.
2. Keep each action in [ExtensionReload.tla](../../../verification/tla/extension_reload/ExtensionReload.tla) aligned to one real event-loop slice (`await` or inline return), and keep `sourceLines` in [view.mjs](../../../verification/tla/extension_reload/view.mjs) non-exported so `/statechart` only sees valid view exports.
3. Replay any failing trace against the real `AraRuntime` using real `asyncio.Event` gates inside `@ext.lifespan`. Fix impossible steps as model drift; report reproducible traces as product bugs.
4. Mutate each passing invariant and the deadlock check in a temporary copy outside the repo, confirm each fails as expected (exit 12 for safety, exit 11 for deadlock), restore, rerun `./verification/run-tla.sh extension_reload`, and advance the sync revision.
