"""Composed collaborators behind `ara.core.session.AraRuntime`.

`AraRuntime` (in `ara.core.session`) is a thin coordinator owning cross-cutting
per-thread state; each module here implements one concern as a small collaborator
object bound to that runtime (or as pure functions/data), and never imports a UI toolkit.
`AraRuntime` exposes their public API through typed `delegate(...)` descriptors.

- `types`             — leaf data types (queue entries, journal records, AskUser payloads, `monotonic`)
- `delegate`          — typed one-line `AraRuntime` -> collaborator method forwarding
- `agui`              — AG-UI adapter/stream, cancelled-run repair, resume entries, `_finish_turn`
- `journal`           — sequenced replay journal, thread status, event/wakeup/reload listeners
- `queue`             — per-thread prompt queue and mid-run steering hook
- `host`              — `RuntimeHost` extension host (+ MCP tool-call observer)
- `builtin_extension` — core `ara` extension (`/plugins`, `/trust`, `/canvas`, `/perf`) + help capability
- `reload`            — extension generation start/retire/reload/shutdown (TLA+ `ExtensionReload`)
- `canvas_service`    — Canvas surface locks, `canvas_txn` transactions, commits, user/extension ops
- `template_service`  — Canvas Template discovery/apply/save (+ model-facing template tools)
- `canvas_tools`      — per-run `ThreadCanvasBackend` for the model `CanvasCapability`
- `surface_actions`   — extension & model surface action verification and dispatch
- `profiles`          — agent introspection and per-thread profiles/workspaces
- `model_select`      — model discovery and model/reasoning/permission settings
- `session_ops`       — session CRUD, lifecycle metadata, fork/resume, snapshots
- `thread_ops`        — idle-thread compaction, export, and Git worktrees
- `recovery`          — cross-process run locks and interrupted-run reconciliation
- `commands`          — slash commands, handler event streaming, status chips
- `ask_user`          — AskUser questions and nested tool approvals
- `runs`              — per-thread locks, detached runs, cancellation, `stream_run`
- `capabilities`      — per-run capability assembly
- `turn` / `turn_state` — single-turn production phases over a `TurnState` record
"""
