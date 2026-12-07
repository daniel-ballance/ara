---
name: formal-verify-hub
description: Verify ProjectHub worker lifecycle changes in ara-core/src/ara/core/hub.py, http/middleware.py, and http/routes_runtime.py, including concurrent startup, subprocess cancellation, active leases, idle drain, stop, and shutdown.
---

# Verify ProjectHub worker lifecycle

From the repository root, run:

```sh
./verification/run-tla.sh hub_workers
uv run pytest -q ara-core/tests/test_hub_projects.py ara-core/tests/test_hub_idle_spindown.py
```

TLC checks all eight safety invariants and built-in deadlock detection in a single traversal (last verified: **334,538 generated / 101,274 distinct states, depth 25, exit 0**). Use external `/statechart` with [view.mjs](../../../verification/tla/hub_workers/view.mjs) for plain-English diagrams and shortest counterexample traces. See [verification/README.md](../../../verification/README.md#projecthub-worker-lifecycle) for baseline counterexamples, live replays, and mutation results.

## Properties

| Check | Promise and user impact |
| --- | --- |
| `SingleLiveWorkerPerProject` | At most one subprocess is alive per project, counting children sent a signal until exit is observed. Overlap consumes resources and can run two workers against the same workspace. |
| `NoOrphanAfterClose` | After `aclose()` returns, every child has exited, including children from requests already admitted. A surviving worker can keep running or listening after shutdown. |
| `NoOrphanAfterStop` | After `stop_worker()` returns, every child has exited unless an `ensure_worker()` call began after stop started. A deleted or stopped project can otherwise retain a serving worker. |
| `NoOrphanAfterCancelledSpawn` | A cancelled `ensure_worker()` call must have reaped its privately created subprocess by the time cancellation returns. A surviving subprocess escapes cleanup and can coexist with a later worker. |
| `NoIdleReapWhileLeased` | Idle reap preserves a worker while an active HTTP response holds its lease. |
| `NoIdleReapWhileChildBusy` | Detached work and pending approvals keep a worker quiescent check from accepting drain. |
| `NoLeaseOnDrainedWorker` | The project lock keeps new leases off a worker that has begun drain. |
| `PassiveNeverSpawns` | Subscribing to events of a sleeping project leaves its process asleep until separate active admission. |
| TLC deadlock check | Every nonterminal state has an enabled transition. Explicit `TerminalStutter` represents a completed bounded run. |

## Coverage and synchronization

Synced to commit `8309d78`.

- **Covered source:** [hub.py](../../../ara-core/src/ara/core/hub.py) (`ChildWorker.is_alive`, `_allocate_loopback_port`, `_finish_cleanup`, `_lock_for`, `ensure_worker`, `_spawn_subprocess_worker`, `stop_worker`, `_terminate_worker`, `_reap_process`, `aclose`, `_close_workers`, `drain_worker`, `_sleeping_response`, and `release_worker_lease`), mapped action-by-action in [HubWorkers.tla](../../../verification/tla/hub_workers/HubWorkers.tla).
- **Idle-drain admission & worker route:** [server.py](../../../ara-core/src/ara/core/server.py), [http/middleware.py](../../../ara-core/src/ara/core/http/middleware.py) (`drain_admission_middleware`), and [http/routes_runtime.py](../../../ara-core/src/ara/core/http/routes_runtime.py) (`build_drain_route` / `POST /_internal/drain`).
- **Regression tests:** [test_hub_projects.py](../../../ara-core/tests/test_hub_projects.py) [test_hub_idle_spindown.py](../../../ara-core/tests/test_hub_idle_spindown.py), and [test_mcp_managed_credentials.py](../../../ara-core/tests/test_mcp_managed_credentials.py). The MCP regressions cover original caller checks before a delete is relayed and credential isolation between the root runtime and a worker.

## Scope and omissions

- **Bounds:** one registered non-primary subprocess project, up to two one-shot `ensure_worker` calls, one `stop_worker`, and one `aclose`. Subprocess identity is the `ensure_worker` caller that launched it. A signalled child remains live until `returncode` is observed. The idle extension adds one exercisable lease per worker identity, a child-busy bit, and a passive subscriber.
- **Modeled:** FIFO `asyncio.Lock` acquisition across ensure, stop, and close sweep; closed admission and cancellation of in-flight startup; late health success racing with shutdown; cancellation at lock wait, shielded creation, and health polling; up to two extra direct `Task.cancel()` deliveries during creation drain or reap (`_finish_cleanup` loops identically for further deliveries); SIGTERM timeout and SIGKILL escalation assuming a signal eventually permits exit to be observed.
- **Omitted:** cancellation of separate stop or close callers, repeated concurrent `aclose()` calls, unexpected signal or reap errors, subprocess descendants, multiple projects, ASGI `child_factory` workers, port reuse/bind races, registry mutations, proxy body transfer and response streaming internals, exact timer values, and general temporal fairness. (Multi-project shutdown, ASGI factories, and telemetry/perf spans remain covered in `test_hub_projects.py`.)

## Maintenance

Follow [maintain-formal-verification-skill](../maintain-formal-verification-skill/SKILL.md) after touching covered code:

1. Diff `ara-core/src/ara/core/hub.py` from the sync revision and check all writers of `_workers`, `_spawn_locks`, `_starting`, `_closed`, and `_close_task`.
2. Remap each TLA+ action to one real event-loop slice (`await` or inline return) before rerunning. Keep `view.mjs` restricted to valid `/statechart` exports (`state`, `step`, `group`, `colors`, `title`).
3. Replay any failing trace against the real `ProjectHub` methods using real or event-gated subprocesses. Fix impossible steps as model drift; treat reproducible traces as product bugs.
4. Mutate each passing check in a temporary directory outside the repo, confirm it fails (exit 12 for safety, exit 11 for deadlock), restore, rerun `./verification/run-tla.sh hub_workers`, and advance the sync revision.
