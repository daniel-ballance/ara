---
name: formal-verify-extensions
description: Verify AraRuntime extension generation refcounting, hot-reload, lifespan retirement, shutdown, and extension/theme/trust/A2UI invariants when changing ara-core/src/ara/core/session.py, ara-core/src/ara/core/plugins.py, ara-core/src/ara/core/a2ui.py, ara-core/src/ara/themes.py, or ara-core/src/ara/settings.py.
---

# Verify extension reload lifecycle and invariants

From the repository root, run:

```sh
./verification/run-tla.sh extension_reload
uv run pytest -q ara-core/tests/test_extension_reload_verification.py ara-core/tests/test_extensions_properties.py
```

TLC checks all five safety invariants and built-in deadlock detection in a single traversal (last verified: **30,132 generated / 13,876 distinct states, depth 18, <1 s, exit 0**). Use external `/statechart` with [view.mjs](../../../verification/tla/extension_reload/view.mjs) for plain-English diagrams and shortest counterexample traces. See [verification/README.md](../../../verification/README.md#extension-reload-and-generation-lifecycle) for baseline counterexamples, live replays, and mutation results.

## Properties

| Check | Promise and user impact |
| --- | --- |
| `NoActiveLifespanStopped` | While an active turn/command/action holds a lease on a generation (and shutdown has not begun), its extension's lifespan remains running—even if a newer generation sharing that extension retires first. Otherwise live tool calls or MCP connections crash mid-flight. |
| `NoOrphanLifespanAfterClose` | After `aclose()` returns, every extension lifespan has stopped—including lifespans from in-flight `start()` or `request_reload()` calls. Otherwise background tasks or MCP subprocesses leak past shutdown. |
| `NoDoubleStartOnSameExtension` | Each `LoadedExtension` instance starts at most once, even across concurrent `start()`, `request_reload()`, and `aclose()` interleavings. Otherwise a second `LifespanHandle` overwrites and strands the first. |
| `ValidHostGenerationBinding` | When idle (no reload in flight and not closing), every active extension's `host._generation_id` equals the committed `currentGen`. Otherwise a losing concurrent reload causes subsequent A2UI button clicks to fail with `409 Conflict`. |
| `NoLeakedRetiredLifespan` | Once all retired generations drain and no start/reload is in flight, every non-current extension is stopped. Otherwise superseded reloads accumulate zombie lifespans. |
| TLC deadlock check | Every nonterminal state has an enabled transition. Explicit `TerminalStutter` represents a completed bounded run. |
| [test_extensions_properties.py](../../../ara-core/tests/test_extensions_properties.py) | `AraTheme` rejects invalid slugs, built-in shadowing, and non-hex CSS injection strings; `A2UICapability` rejects empty/whitespace and `:`-namespaced model surface IDs with `ModelRetry`; workspace `.env` never injects protected host keys (`ARA_TRUST_*`, `ARA_NO_OVERLAY`, `ARA_CONFIG_DIR`, `ARA_SERVER_TOKEN`, `PYTHONPATH`, `UV_*`). |

## Coverage and synchronization

Synced to commit `46cb563cde7ba5e284f15bf30f8ac02acbd51e04` of [session.py](../../../ara-core/src/ara/core/session.py), [plugins.py](../../../ara-core/src/ara/core/plugins.py), [a2ui.py](../../../ara-core/src/ara/core/a2ui.py), [themes.py](../../../ara-core/src/ara/themes.py), and [settings.py](../../../ara-core/src/ara/settings.py).

- **Covered lifecycle source:** [session.py](../../../ara-core/src/ara/core/session.py) (`_bind_generation_hosts`, `_referenced_extension_ids`, `_stop_extensions`, `_start_generation`, `_schedule_generation_retire`, `start`, `request_reload`, `aclose`) and [plugins.py](../../../ara-core/src/ara/core/plugins.py) (`LifespanHandle.start`/`stop`, `PluginGeneration.acquire`/`release`/`mark_retired`/`wait_drained`, `PluginRegistry.prepare`), mapped action-by-action in [ExtensionReload.tla](../../../verification/tla/extension_reload/ExtensionReload.tla).
- **Regression & property tests:** [test_extension_reload_verification.py](../../../ara-core/tests/test_extension_reload_verification.py) and [test_extensions_properties.py](../../../ara-core/tests/test_extensions_properties.py).

## Scope and omissions

- **TLA+ bounds:** one runtime, one extension slot across up to three generations (`1..3`) and three extension instances (`e1`, `e2`, `e3`), one initial `start()`, two concurrent/sequential `request_reload()` calls (each able to warmly reuse a running extension or allocate a fresh instance, and cancel during startup), one active turn holding a generation lease, per-generation `_retire()` background tasks, and one `aclose()`.
- **Omitted from TLA+:** multi-extension partial startup failures inside one `_start_generation()` loop (covered by `test_extensions_core.py`), lifespan stop timeouts exceeding 15 s, repeated concurrent `aclose()` calls, filesystem watching/reload listeners, and general temporal fairness.
- **Hypothesis bounds:** 100 deterministic examples per property (`derandomize=True`); covers slug/hex fuzzing, colon & whitespace surface IDs, and protected `.env` host keys.

## Maintenance

Follow [maintain-formal-verification-skill](../maintain-formal-verification-skill/SKILL.md) after touching covered code:

1. Diff the covered files from the sync revision and audit all writers of `_started`, `_closed`, `_retired_generations`, `_inflight_generations`, `_inflight_lifecycle_tasks`, `loaded.started`, `loaded.lifespan`, and `loaded.host._generation_id`.
2. Keep each action in [ExtensionReload.tla](../../../verification/tla/extension_reload/ExtensionReload.tla) aligned to one real event-loop slice (`await` or inline return), and keep `sourceLines` in [view.mjs](../../../verification/tla/extension_reload/view.mjs) non-exported so `/statechart` only sees valid view exports.
3. Replay any failing trace against the real `AraRuntime` using real `asyncio.Event` gates inside `@ext.lifespan`. Fix impossible steps as model drift; report reproducible traces as product bugs.
4. Mutate each passing invariant and the deadlock check in a temporary copy outside the repo, confirm each fails as expected (exit 12 for safety, exit 11 for deadlock), restore, rerun `./verification/run-tla.sh extension_reload`, and advance the sync revision.
