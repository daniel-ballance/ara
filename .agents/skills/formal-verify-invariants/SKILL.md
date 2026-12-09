---
name: formal-verify-invariants
description: Run and maintain Ara's Hypothesis and fast-check properties when changing session repair, turn forks, JSONL persistence, AG-UI transcript or wire reducers, JSON patches, Canvas checkpoints, commits, form drafts, ThreadStore hydration and journal sequencing, or sidebar thread lifecycle partitioning and triage.
---

# Verify session, AG-UI, and thread lifecycle invariants

From the repository root, run:

```sh
./verification/check-sync.sh
uv run pytest -q ara-core/tests/test_sessions_properties.py ara-core/tests/test_sessions_and_headless.py \
  ara-core/tests/test_canvas{,_persistence,_http,_capability,_codrive_properties}.py \
  ara-core/tests/test_canvas_template_{properties,storage,integration}.py ara-core/tests/test_canvas_console_contracts.py
pnpm --filter ara-web test -- src/lib/stores/reducer.property.test.ts src/lib/stores/canvasCoDrive.property.test.ts src/lib/stores/canvasDraftRecovery.test.ts src/lib/stores/canvasConfirmation.test.ts src/lib/threadLifecycle.property.test.ts
```

Ensure dev dependencies are synced (`uv sync --extra all` and `pnpm install --frozen-lockfile` at repo root). `hypothesis` stays in the workspace `dev` dependency group and `fast-check` stays in `ara-web` `devDependencies` (zero runtime or bundle overhead). The six original Canvas properties remain in `test_canvas.py`. Persistence, HTTP, and capability acceptance tests now run from separate modules.

## Properties

| Harness | Promises and user impact |
| --- | --- |
| [test_sessions_properties.py](../../../ara-core/tests/test_sessions_properties.py) | `sanitize_resumed_messages` and `close_user_cancelled_tool_calls` close every unanswered tool call across history without clobbering real results, are idempotent, and label only newly synthesized cancellation returns. `slice_messages_through_turn` preserves exact turn prefixes and boundary tool results. `messages_to_agui_snapshot` preserves prompts and tool links without projecting response-level retries as tool results. `_validate_session_id` accepts only strict ASCII IDs. `SessionStore.save`/`load`/`update_meta` round-trip canonical histories and preserve message bytes verbatim (including `U+2028`). |
| [test_canvas.py](../../../ara-core/tests/test_canvas.py) | Enforces frozen inline content, layout permutation and one-way promotion, model isolation from extension surfaces, nested JSON safety on render/update, bounded manifests and IDs, and exact historical payloads and membership across nested forks and compaction rebases. |
| [test_canvas_codrive_properties.py](../../../ara-core/tests/test_canvas_codrive_properties.py) | Pointers preserve siblings and whitespace or empty keys, and distinguish assignments of JSON null from deletion. Static arguments take precedence. Model edits to mapped inputs or action context references revoke trust. Confirmations are scoped, expiring and single-use. Presence leases and activity expire independently and obey capacity bounds under interleaved reports and departures. |
| [test_canvas_template_properties.py](../../../ara-core/tests/test_canvas_template_properties.py) and [test_canvas_template_storage.py](../../../ara-core/tests/test_canvas_template_storage.py) | Export and application preserve tile content, extension-owned tiles, and inline cards. Invalid batches leave existing Canvas state intact. Storage preserves scope and provenance, closes rejected descriptors, validates schemas offline, tolerates broken siblings, and admits one non-overwriting writer per name. |
| [reducer.property.test.ts](../../../ara-web/src/lib/stores/reducer.property.test.ts) | `applyJsonPatch` never mutates input docs, never pollutes prototypes (`__proto__`, `constructor`, `prototype`), and tolerates malformed ops/pointers. Terminal AG-UI events (`RUN_FINISHED`, `RUN_ERROR`) settle all in-flight items and reset streaming cursors/buffers; `MESSAGES_SNAPSHOT` replaces live buffers. `ara.notice` deduplicates by trimmed non-empty `id` while preserving unkeyed notices. `accumulateUsage` keeps totals finite and non-negative. `ThreadStore` records wire replies, enforces monotonic journal sequence deduplication, resets cleanly on server restart, derives `hasError` from snapshot status, replays post-snapshot buffered hydration events exactly once, and keeps idle-thread `ara.ask_user` prompts non-running (`isRunning === false`, returning to `'idle'` on resolve). Canvas properties cover persistent revision gaps, server precedence over local drafts on changed paths, action prompts containing delimiters and command prefixes, and complete thread reset. |
| [threadLifecycle.property.test.ts](../../../ara-web/src/lib/threadLifecycle.property.test.ts) | `buildSidebarModel` partitions every qualifying non-archived thread into **exactly one** section across both `inbox` and `folders` layouts with monotonic query/project filtering and duplicate-free `inboxOrder`. Attention-demanding threads (`running`, `needs_approval`, `needs_answer`, unseen `error`) are never hidden in `snoozed` or `settled`. `resolveRowStatus` enforces strict precedence (`approval > input > working > failed > woke > done > null`), visiting at or after completion/wake clears unseen/woke markers, `nextLifecycleDeadline` aligns with snooze expiry, `autoSettleDays` is monotonic and never auto-settles pinned/unseen/disabled threads, `snoozeOptions` yields 3–5 strictly future sorted minute-unique options, `toLocalInputValue`/`parseCustomSnooze` round-trip future times and reject past/malformed inputs, `nextThreadKey` never repeats the removed key, and duration formatters never emit `NaN` or negative outputs. |

## Coverage and synchronization

Synced to commit `5fa9d17`.

- **Python session & runtime:** [sessions.py](../../../ara-core/src/ara/core/sessions.py), [session_transforms.py](../../../ara-core/src/ara/core/session_transforms.py), [runtime/session_ops.py](../../../ara-core/src/ara/core/runtime/session_ops.py), [runtime/surface_actions.py](../../../ara-core/src/ara/core/runtime/surface_actions.py).
- **Python Canvas state:** [canvas/models.py](../../../ara-core/src/ara/core/canvas/models.py), [canvas/state.py](../../../ara-core/src/ara/core/canvas/state.py), [canvas/surfaces.py](../../../ara-core/src/ara/core/canvas/surfaces.py), [canvas/layout.py](../../../ara-core/src/ara/core/canvas/layout.py), [canvas/lifecycle.py](../../../ara-core/src/ara/core/canvas/lifecycle.py).
- **Canvas co-driving and templates:** [canvas/pointers.py](../../../ara-core/src/ara/core/canvas/pointers.py), [canvas/templates_apply.py](../../../ara-core/src/ara/core/canvas/templates_apply.py), [canvas_presence.py](../../../ara-core/src/ara/core/canvas_presence.py), [codrive/policy.py](../../../ara-core/src/ara/core/codrive/policy.py), [codrive/args.py](../../../ara-core/src/ara/core/codrive/args.py), [template_library/storage.py](../../../ara-core/src/ara/core/template_library/storage.py), [template_library/validation.py](../../../ara-core/src/ara/core/template_library/validation.py), [template_library/export.py](../../../ara-core/src/ara/core/template_library/export.py).
- **Web reducer, hydration, co-drive & lifecycle:** [reducer.ts](../../../ara-web/src/lib/stores/reducer.ts), [canvasReducer.ts](../../../ara-web/src/lib/stores/canvasReducer.ts), [canvasCoDrive.ts](../../../ara-web/src/lib/stores/canvasCoDrive.ts), [canvasDiff.ts](../../../ara-ui/src/canvas/canvasDiff.ts), [canvasConfirmation.svelte.ts](../../../ara-ui/src/canvas/canvasConfirmation.svelte.ts), [canvasPresence.svelte.ts](../../../ara-web/src/lib/stores/canvasPresence.svelte.ts), [canvasDraftSync.ts](../../../ara-web/src/lib/stores/canvasDraftSync.ts), [wireHistory.ts](../../../ara-web/src/lib/stores/wireHistory.ts), [thread.svelte.ts](../../../ara-web/src/lib/stores/thread.svelte.ts), [threadLifecycle.ts](../../../ara-web/src/lib/threadLifecycle.ts).

- **Console runtime boundaries:** [test_canvas_console_contracts.py](../../../ara-core/tests/test_canvas_console_contracts.py) checks disjoint module and session sidecars, request-only CoDriver context, snapshot export round-trips, and the persisted frozen flag on mounted tiles.

See [verification/README.md](../../../verification/README.md#session-and-ag-ui-property-invariants) for the full record of 11 baseline counterexamples discovered and fixed, plus mutation-check coverage.

## Scope and omissions

- **Python bounds:** 100 deterministic Hypothesis examples per property; histories with 0–5 user turns, 0–3 responses per turn, up to 3 parallel calls per response, reused IDs, tool-bound legacy retries, and response-level retry feedback. Canonical round-trips and intentional Pydantic AI legacy-retry migrations are verified separately. Canvas properties include up to seven recorded turns with updates, removals, early and nested forks, and nested JSON rejection. Excludes orphan tool returns without prior calls and provider-native tool parts.
- **Web bounds:** 100 `fast-check` runs per property (seed `42`); JSON values to depth 2, up to 12 patch ops, up to 3 runs of 18 events + start/terminal events, and journal batches up to 20 events. Runs in Vitest without a live browser or server (live DOM/SSE behavior is covered by `ui-qa-web`).

## Maintenance

Follow [maintain-formal-verification-skill](../maintain-formal-verification-skill/SKILL.md) after touching covered transforms:

1. Rerun both harnesses before and after changes. Keep shrunk failing cases as explicit regressions or within the smallest matching property.
2. When a serialization/schema change is intentional (such as an upstream adapter migration), keep exact-equality checks for canonical data and assert semantic equivalence separately for migrated formats.
3. For any newly added property that passes on the first run, verify it fails on a scratch break of the guarded code, then restore and rerun.
