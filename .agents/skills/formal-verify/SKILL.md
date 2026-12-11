---
name: formal-verify
description: Reconcile or create Ara TLA+ models and Hypothesis/fast-check property suites when `./verification/check-sync.sh` reports drift or when verifying async lifecycle protocols and data invariants.
---

# Formal Verification Workflow

`verification/manifest.json` tracks every verified area, its `sync_commit`, covered source files, TLA+ model directory, and exact verification commands. Run `./verification/check-sync.sh` to see drifted areas and their commands.

## Tool Selection
- **Async interleavings, locks, cancellation, lifecycles:** Model in TLA+ (`verification/tla/<area>/`) and run `./verification/run-tla.sh <area>`.
- **Deterministic Python/TS transforms:** Property-test real functions with Hypothesis (`ara-core/tests/`) or `fast-check` (`ara-web/src/`). Do not hand-model pure functions in TLA+.

## Reconciliation & Creation Rules
1. **Audit from the code:** Diff covered files from `sync_commit` to `HEAD`; check all writers of guarded state (locks, registries, admission flags, task maps, queues, persisted records).
2. **Faithful event-loop slices:** Map each TLA+ action to one real event-loop slice from resume through the next `await` or inline return. Model repeated direct `asyncio.Task.cancel()` at cleanup/reap awaits (`anyio.CancelScope(shield=True)` does not shield repeated direct `Task.cancel()`).
3. **Never weaken invariants to force a pass:** Update models/harnesses to match code before rerunning.
4. **Live-gate counterexamples:** Replay every TLA+ failure against real code with real subprocesses/loopback HTTP and `asyncio.Event` suspension gates (not instant mocks). Fix impossible steps as model drift; keep reproduced bugs as product findings.
5. **Mutation-check passes:** Before advancing `sync_commit`, mutate the model or code in a temp copy outside the repo to verify the check fails (TLC exit 12 safety / 11 deadlock, or property failure), then restore and rerun.
6. **Sync cleanly:** Update `sync_commit` (and `covered` if files moved) in `verification/manifest.json` only after all checks pass, then verify `./verification/check-sync.sh` exits `0`.
