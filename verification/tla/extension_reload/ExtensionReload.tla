---- MODULE ExtensionReload ----
EXTENDS Naturals, FiniteSets, Sequences

(*
 * Reconciled model of AraRuntime extension generation refcounting, hot-reload,
 * lifespan retirement, and shutdown in:
 *   - ara-core/src/ara/core/session.py (aclose)
 *   - ara-core/src/ara/core/runtime/reload.py (start, start_generation, request_reload,
 *     schedule_generation_retire, referenced_extension_ids, cancel_inflight_lifecycles, shutdown_sweep)
 *   - ara-core/src/ara/core/runtime/canvas_service.py (commit_extension_render/update/remove,
 *     reconcile_surfaces_after_reload) and surface_actions.py (verify_action, dispatch_action)
 *   - ara-core/src/ara/core/plugins/{lifespan,generation,registry}.py
 *     (LifespanHandle, PluginGeneration, PluginRegistry.prepare)
 *
 * Each action models one real event-loop slice between awaits.
 *)

Exts == {"e1", "e2", "e3"}
Gens == 1..3
Reloads == {"r1", "r2"}

VARIABLES
    currentGen,       \* Currently committed generation id (1..3)
    nextGenId,        \* Monotonic generation allocator (starts at 2)
    genExt,           \* [Gens -> Exts \cup {"none"}]
    genRef,           \* [Gens -> 0..1] active turn lease count
    genRetired,       \* [Gens -> BOOLEAN]
    genInRetiredMap,  \* [Gens -> BOOLEAN] membership in _retired_generations
    inflightGens,     \* SUBSET Gens: keys currently in _inflight_generations
    retirePhase,      \* [Gens -> {"idle", "waiting", "done"}]
    extState,         \* [Exts -> {"unstarted", "starting", "running", "stopped"}]
    startCount,       \* [Exts -> 0..2] number of LifespanHandle.start() invocations
    hostGen,          \* [Exts -> 0..3] loaded.host._generation_id
    startedFlag,      \* self._started
    closed,           \* self._closed
    startPhase,       \* {"idle", "starting", "committing", "cleanup", "done", "cancelled"}
    startKeep,        \* SUBSET Exts: keep_ids for start() loser cleanup
    reloadPhase,      \* [Reloads -> {"idle", "starting", "committing", "cleanup", "done", "cancelled"}]
    reloadGen,        \* [Reloads -> 0..3] candidate generation id
    reloadExt,        \* [Reloads -> Exts \cup {"none"}] candidate extension
    reloadKeep,       \* [Reloads -> SUBSET Exts] keep_ids for loser cleanup
    turnPhase,        \* {"idle", "active", "done"}
    turnGen,          \* 0..3 leased generation id
    closePhase,       \* {"idle", "draining", "done"}
    surfaceExt,       \* Exts \cup {"none"}: ExtensionBinding.ext_instance_uid of issued tile
    surfaceGen,       \* 0..3: ExtensionBinding.generation_id of issued tile
    surfaceStale,     \* BOOLEAN: SurfaceRecord.stale
    reconcilePending, \* [Reloads -> BOOLEAN]: pending _reconcile_surfaces_after_reload() per reload
    retiredRemovedLive \* BOOLEAN history bit: TRUE if a non-current host ever removed a live current tile

vars == <<
    currentGen, nextGenId, genExt, genRef, genRetired, genInRetiredMap, inflightGens,
    retirePhase, extState, startCount, hostGen, startedFlag, closed,
    startPhase, startKeep, reloadPhase, reloadGen, reloadExt, reloadKeep,
    turnPhase, turnGen, closePhase,
    surfaceExt, surfaceGen, surfaceStale, reconcilePending, retiredRemovedLive
>>

\* Exact mirror of AraRuntime._referenced_extension_ids(exclude_gen_id=excludeGid)
ReferencedExts(excludeGid) ==
    LET liveGens ==
            (IF currentGen # excludeGid THEN {currentGen} ELSE {})
            \cup {g \in Gens : g # excludeGid /\ genInRetiredMap[g]}
            \cup {g \in inflightGens : g # excludeGid}
    IN {genExt[g] : g \in liveGens} \ {"none"}

Init ==
    /\ currentGen = 1
    /\ nextGenId = 2
    /\ genExt = [g \in Gens |-> IF g = 1 THEN "e1" ELSE "none"]
    /\ genRef = [g \in Gens |-> 0]
    /\ genRetired = [g \in Gens |-> FALSE]
    /\ genInRetiredMap = [g \in Gens |-> FALSE]
    /\ inflightGens = {}
    /\ retirePhase = [g \in Gens |-> "idle"]
    /\ extState = [e \in Exts |-> "unstarted"]
    /\ startCount = [e \in Exts |-> 0]
    /\ hostGen = [e \in Exts |-> 0]
    /\ startedFlag = FALSE
    /\ closed = FALSE
    /\ startPhase = "idle"
    /\ startKeep = {}
    /\ reloadPhase = [r \in Reloads |-> "idle"]
    /\ reloadGen = [r \in Reloads |-> 0]
    /\ reloadExt = [r \in Reloads |-> "none"]
    /\ reloadKeep = [r \in Reloads |-> {}]
    /\ turnPhase = "idle"
    /\ turnGen = 0
    /\ closePhase = "idle"
    /\ surfaceExt = "none"
    /\ surfaceGen = 0
    /\ surfaceStale = FALSE
    /\ reconcilePending = [r \in Reloads |-> FALSE]
    /\ retiredRemovedLive = FALSE

\* --- Initial AraRuntime.start() ---
BeginStart ==
    /\ startPhase = "idle"
    /\ ~startedFlag
    /\ ~closed
    /\ LET e == genExt[1] IN
       /\ startPhase' = "starting"
       /\ inflightGens' = inflightGens \cup {1}
       /\ hostGen' = [hostGen EXCEPT ![e] = IF @ = 0 THEN 1 ELSE @]
       /\ extState' = [extState EXCEPT ![e] = "starting"]
       /\ startCount' = [startCount EXCEPT ![e] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ UNCHANGED <<
        currentGen, nextGenId, genExt, genRef, genRetired, genInRetiredMap,
        retirePhase, startedFlag, closed, startKeep,
        reloadPhase, reloadGen, reloadExt, reloadKeep, turnPhase, turnGen, closePhase,
        surfaceExt, surfaceGen, surfaceStale, reconcilePending, retiredRemovedLive
       >>

FinishStart ==
    /\ startPhase = "starting"
    /\ LET e == genExt[1] IN
       /\ startPhase' = "committing"
       /\ extState' = [extState EXCEPT ![e] = IF @ = "starting" THEN "running" ELSE @]
    /\ UNCHANGED <<
        currentGen, nextGenId, genExt, genRef, genRetired, genInRetiredMap, inflightGens,
        retirePhase, startCount, hostGen, startedFlag, closed, startKeep,
        reloadPhase, reloadGen, reloadExt, reloadKeep, turnPhase, turnGen, closePhase,
        surfaceExt, surfaceGen, surfaceStale, reconcilePending, retiredRemovedLive
       >>

CancelStart ==
    /\ startPhase = "starting"
    /\ LET e == genExt[1] IN
       /\ extState' = [extState EXCEPT ![e] = "stopped"]
       /\ inflightGens' = inflightGens \ {1}
       /\ startPhase' = "cancelled"
    /\ UNCHANGED <<
        currentGen, nextGenId, genExt, genRef, genRetired, genInRetiredMap,
        retirePhase, startCount, hostGen, startedFlag, closed, startKeep,
        reloadPhase, reloadGen, reloadExt, reloadKeep, turnPhase, turnGen, closePhase,
        surfaceExt, surfaceGen, surfaceStale, reconcilePending, retiredRemovedLive
       >>

CommitStart ==
    /\ startPhase = "committing"
    /\ inflightGens' = inflightGens \ {1}
    /\ IF closed \/ currentGen > 1 THEN
         /\ startKeep' = IF closed THEN {} ELSE ReferencedExts(1)
         /\ startPhase' = "cleanup"
         /\ UNCHANGED <<hostGen, startedFlag>>
       ELSE
         /\ hostGen' = [hostGen EXCEPT ![genExt[1]] = 1]
         /\ startedFlag' = TRUE
         /\ startPhase' = "done"
         /\ UNCHANGED startKeep
    /\ UNCHANGED <<
        currentGen, nextGenId, genExt, genRef, genRetired, genInRetiredMap,
        retirePhase, extState, startCount, closed,
        reloadPhase, reloadGen, reloadExt, reloadKeep, turnPhase, turnGen, closePhase,
        surfaceExt, surfaceGen, surfaceStale, reconcilePending, retiredRemovedLive
       >>

CleanupStartLoser ==
    /\ startPhase = "cleanup"
    /\ LET e == genExt[1] IN
       /\ IF ~(e \in startKeep) /\ extState[e] = "running" THEN
            extState' = [extState EXCEPT ![e] = "stopped"]
          ELSE
            UNCHANGED extState
       /\ startPhase' = "done"
    /\ UNCHANGED <<
        currentGen, nextGenId, genExt, genRef, genRetired, genInRetiredMap, inflightGens,
        retirePhase, startCount, hostGen, startedFlag, closed, startKeep,
        reloadPhase, reloadGen, reloadExt, reloadKeep, turnPhase, turnGen, closePhase,
        surfaceExt, surfaceGen, surfaceStale, reconcilePending, retiredRemovedLive
       >>

\* --- Active turn / command / action leasing current generation ---
AcquireTurn ==
    /\ turnPhase = "idle"
    /\ startedFlag
    /\ ~closed
    /\ extState[genExt[currentGen]] = "running"
    /\ turnPhase' = "active"
    /\ turnGen' = currentGen
    /\ genRef' = [genRef EXCEPT ![currentGen] = @ + 1]
    /\ UNCHANGED <<
        currentGen, nextGenId, genExt, genRetired, genInRetiredMap, inflightGens,
        retirePhase, extState, startCount, hostGen, startedFlag, closed,
        startPhase, startKeep, reloadPhase, reloadGen, reloadExt, reloadKeep, closePhase,
        surfaceExt, surfaceGen, surfaceStale, reconcilePending, retiredRemovedLive
       >>

ReleaseTurn ==
    /\ turnPhase = "active"
    /\ turnPhase' = "done"
    /\ genRef' = [genRef EXCEPT ![turnGen] = @ - 1]
    /\ UNCHANGED <<
        currentGen, nextGenId, genExt, genRetired, genInRetiredMap, inflightGens,
        retirePhase, extState, startCount, hostGen, startedFlag, closed,
        startPhase, startKeep, reloadPhase, reloadGen, reloadExt, reloadKeep, turnGen, closePhase,
        surfaceExt, surfaceGen, surfaceStale, reconcilePending, retiredRemovedLive
       >>

\* --- Extension attempts to render/update a Canvas surface ---
\* Mirrors _commit_extension_render / _commit_extension_update:
\* checks _is_active_extension_uid(e) under _surface_lock and re-stamps generation_id from plugins.current.
\* Retired extensions (e # genExt[currentGen]) are rejected and leave surface state unchanged.
IssueOrUpdateSurface(e) ==
    /\ startedFlag
    /\ ~closed
    /\ extState[e] = "running"
    /\ IF e = genExt[currentGen] THEN
         /\ surfaceExt' = e
         /\ surfaceGen' = currentGen
         /\ surfaceStale' = FALSE
       ELSE
         UNCHANGED <<surfaceExt, surfaceGen, surfaceStale>>
    /\ UNCHANGED <<
        currentGen, nextGenId, genExt, genRef, genRetired, genInRetiredMap, inflightGens,
        retirePhase, extState, startCount, hostGen, startedFlag, closed,
        startPhase, startKeep, reloadPhase, reloadGen, reloadExt, reloadKeep,
        turnPhase, turnGen, closePhase, reconcilePending, retiredRemovedLive
       >>

SurfaceExists == surfaceExt # "none" \/ surfaceStale

CanRemoveSurface(e) == e = genExt[currentGen]

RemoveSurface(e) ==
    /\ startedFlag
    /\ ~closed
    /\ extState[e] = "running"
    /\ SurfaceExists
    /\ IF CanRemoveSurface(e) THEN
         /\ surfaceExt' = "none"
         /\ surfaceGen' = 0
         /\ surfaceStale' = FALSE
         /\ retiredRemovedLive' = (retiredRemovedLive \/ (e # genExt[currentGen] /\ surfaceExt = genExt[currentGen] /\ ~surfaceStale))
       ELSE
         UNCHANGED <<surfaceExt, surfaceGen, surfaceStale, retiredRemovedLive>>
    /\ UNCHANGED <<
        currentGen, nextGenId, genExt, genRef, genRetired, genInRetiredMap, inflightGens,
        retirePhase, extState, startCount, hostGen, startedFlag, closed,
        startPhase, startKeep, reloadPhase, reloadGen, reloadExt, reloadKeep,
        turnPhase, turnGen, closePhase, reconcilePending
       >>

\* Follow the new thread's tile after cloning. Its payload survives without its binding.
ForkSurface ==
    /\ ~closed
    /\ surfaceExt # "none"
    /\ surfaceExt' = "none"
    /\ surfaceGen' = 0
    /\ surfaceStale' = TRUE
    /\ UNCHANGED <<
        currentGen, nextGenId, genExt, genRef, genRetired, genInRetiredMap, inflightGens,
        retirePhase, extState, startCount, hostGen, startedFlag, closed,
        startPhase, startKeep, reloadPhase, reloadGen, reloadExt, reloadKeep,
        turnPhase, turnGen, closePhase, reconcilePending, retiredRemovedLive
       >>

\* The tile represents a real matching Button. Dispatch observes admission
\* in this slice; leasing and releasing the handler generation are modeled above.
VerifyAction ==
    IF surfaceExt \in Exts THEN
        /\ ~surfaceStale
        /\ surfaceExt = genExt[currentGen]
        /\ extState[surfaceExt] = "running"
    ELSE FALSE

DispatchAction(accepted) ==
    /\ ~closed
    /\ accepted = VerifyAction
    /\ UNCHANGED vars

\* --- Per-reload _reconcile_surfaces_after_reload() ---
\* Runs outside _reload_lock, possibly out-of-order across concurrent reloads r1/r2.
\* Recomputes active_ext_uids and generation_id from live plugins.current inside _surface_lock.
ReconcileSurface(r) ==
    /\ reconcilePending[r]
    /\ ~closed
    /\ IF SurfaceExists /\ ~surfaceStale THEN
         IF surfaceExt = genExt[currentGen] THEN
           /\ surfaceGen' = currentGen
           /\ UNCHANGED surfaceStale
         ELSE
           /\ surfaceStale' = TRUE
           /\ UNCHANGED surfaceGen
       ELSE
         UNCHANGED <<surfaceGen, surfaceStale>>
    /\ reconcilePending' = [reconcilePending EXCEPT ![r] = FALSE]
    /\ UNCHANGED <<
        currentGen, nextGenId, genExt, genRef, genRetired, genInRetiredMap, inflightGens,
        retirePhase, extState, startCount, hostGen, startedFlag, closed,
        startPhase, startKeep, reloadPhase, reloadGen, reloadExt, reloadKeep,
        turnPhase, turnGen, closePhase, surfaceExt, retiredRemovedLive
       >>

\* --- request_reload() prepare + start outside _reload_lock ---
\* PluginRegistry.prepare() ONLY warmly reuses an extension when prev_loaded.started (running).
\* _bind_generation_hosts(..., update_existing=False) NEVER mutates hostGen on reused extensions.
PrepareReload(r, reuse) ==
    /\ reloadPhase[r] = "idle"
    /\ ~closed
    /\ nextGenId <= 3
    /\ (reuse => extState[genExt[currentGen]] = "running")
    /\ LET gid == nextGenId
           candExt == IF reuse THEN genExt[currentGen]
                      ELSE IF r = "r1" THEN "e2" ELSE "e3"
       IN
       /\ nextGenId' = nextGenId + 1
       /\ genExt' = [genExt EXCEPT ![gid] = candExt]
       /\ reloadGen' = [reloadGen EXCEPT ![r] = gid]
       /\ reloadExt' = [reloadExt EXCEPT ![r] = candExt]
       /\ inflightGens' = inflightGens \cup {gid}
       /\ reloadPhase' = [reloadPhase EXCEPT ![r] = "prepared"]
    /\ UNCHANGED <<
        currentGen, genRef, genRetired, genInRetiredMap,
        retirePhase, extState, startCount, hostGen, startedFlag, closed,
        startPhase, startKeep, reloadKeep, turnPhase, turnGen, closePhase,
        surfaceExt, surfaceGen, surfaceStale, reconcilePending, retiredRemovedLive
       >>

BeginReloadStart(r) ==
    /\ reloadPhase[r] = "prepared"
    /\ LET gid == reloadGen[r]
           candExt == reloadExt[r]
           needsStart == ~closed /\ extState[candExt] # "running"
       IN
       IF needsStart THEN
         /\ hostGen' = [hostGen EXCEPT ![candExt] = IF @ = 0 THEN gid ELSE @]
         /\ reloadPhase' = [reloadPhase EXCEPT ![r] = "starting"]
         /\ extState' = [extState EXCEPT ![candExt] = "starting"]
         /\ startCount' = [startCount EXCEPT ![candExt] = IF @ < 2 THEN @ + 1 ELSE 2]
       ELSE
         /\ reloadPhase' = [reloadPhase EXCEPT ![r] = "committing"]
         /\ UNCHANGED <<hostGen, extState, startCount>>
    /\ UNCHANGED <<
        currentGen, nextGenId, genExt, genRef, genRetired, genInRetiredMap, inflightGens,
        retirePhase, startedFlag, closed, startPhase, startKeep,
        reloadGen, reloadExt, reloadKeep, turnPhase, turnGen, closePhase,
        surfaceExt, surfaceGen, surfaceStale, reconcilePending, retiredRemovedLive
       >>

FinishReloadStart(r) ==
    /\ reloadPhase[r] = "starting"
    /\ LET e == reloadExt[r] IN
       /\ extState' = [extState EXCEPT ![e] = IF @ = "starting" THEN "running" ELSE @]
       /\ reloadPhase' = [reloadPhase EXCEPT ![r] = "committing"]
    /\ UNCHANGED <<
        currentGen, nextGenId, genExt, genRef, genRetired, genInRetiredMap, inflightGens,
        retirePhase, startCount, hostGen, startedFlag, closed, startPhase, startKeep,
        reloadGen, reloadExt, reloadKeep, turnPhase, turnGen, closePhase,
        surfaceExt, surfaceGen, surfaceStale, reconcilePending, retiredRemovedLive
       >>

CancelReloadStart(r) ==
    /\ reloadPhase[r] = "starting"
    /\ LET e == reloadExt[r]
           gid == reloadGen[r]
       IN
       /\ extState' = [extState EXCEPT ![e] = "stopped"]
       /\ inflightGens' = inflightGens \ {gid}
       /\ reloadPhase' = [reloadPhase EXCEPT ![r] = "cancelled"]
    /\ UNCHANGED <<
        currentGen, nextGenId, genExt, genRef, genRetired, genInRetiredMap,
        retirePhase, startCount, hostGen, startedFlag, closed, startPhase, startKeep,
        reloadGen, reloadExt, reloadKeep, turnPhase, turnGen, closePhase,
        surfaceExt, surfaceGen, surfaceStale, reconcilePending, retiredRemovedLive
       >>

CommitReload(r) ==
    /\ reloadPhase[r] = "committing"
    /\ LET gid == reloadGen[r]
           candExt == reloadExt[r]
       IN
       /\ inflightGens' = inflightGens \ {gid}
       /\ IF closed \/ currentGen > gid THEN
            /\ reloadKeep' = [reloadKeep EXCEPT ![r] = IF closed THEN {} ELSE ReferencedExts(gid)]
            /\ reloadPhase' = [reloadPhase EXCEPT ![r] = "cleanup"]
            /\ UNCHANGED <<currentGen, genRetired, genInRetiredMap, retirePhase, hostGen, startedFlag, reconcilePending>>
          ELSE
            /\ currentGen' = gid
            /\ hostGen' = [hostGen EXCEPT ![candExt] = gid]
            /\ startedFlag' = TRUE
            /\ genRetired' = [genRetired EXCEPT ![currentGen] = TRUE]
            /\ genInRetiredMap' = [genInRetiredMap EXCEPT ![currentGen] = TRUE]
            /\ retirePhase' = [retirePhase EXCEPT ![currentGen] = "waiting"]
            /\ reloadPhase' = [reloadPhase EXCEPT ![r] = "done"]
            /\ reconcilePending' = [reconcilePending EXCEPT ![r] = TRUE]
            /\ UNCHANGED reloadKeep
    /\ UNCHANGED <<
        nextGenId, genExt, genRef, extState, startCount, closed,
        startPhase, startKeep, reloadGen, reloadExt, turnPhase, turnGen, closePhase,
        surfaceExt, surfaceGen, surfaceStale, retiredRemovedLive
       >>

CleanupReloadLoser(r) ==
    /\ reloadPhase[r] = "cleanup"
    /\ LET e == reloadExt[r] IN
       /\ IF ~(e \in reloadKeep[r]) /\ extState[e] = "running" THEN
            extState' = [extState EXCEPT ![e] = "stopped"]
          ELSE
            UNCHANGED extState
       /\ reloadPhase' = [reloadPhase EXCEPT ![r] = "done"]
    /\ UNCHANGED <<
        currentGen, nextGenId, genExt, genRef, genRetired, genInRetiredMap, inflightGens,
        retirePhase, startCount, hostGen, startedFlag, closed, startPhase, startKeep,
        reloadGen, reloadExt, reloadKeep, turnPhase, turnGen, closePhase,
        surfaceExt, surfaceGen, surfaceStale, reconcilePending, retiredRemovedLive
       >>

\* --- Background _retire() task ---
\* Dynamically checks _referenced_extension_ids() under _reload_lock after draining!
RunRetire(g) ==
    /\ retirePhase[g] = "waiting"
    /\ genRetired[g]
    /\ genRef[g] = 0
    /\ ~closed
    /\ LET e == genExt[g]
           stillUsed == e \in ReferencedExts(g)
       IN
       /\ IF ~stillUsed /\ extState[e] = "running" THEN
            extState' = [extState EXCEPT ![e] = "stopped"]
          ELSE
            UNCHANGED extState
       /\ genInRetiredMap' = [genInRetiredMap EXCEPT ![g] = FALSE]
       /\ retirePhase' = [retirePhase EXCEPT ![g] = "done"]
    /\ UNCHANGED <<
        currentGen, nextGenId, genExt, genRef, genRetired, inflightGens,
        startCount, hostGen, startedFlag, closed, startPhase, startKeep,
        reloadPhase, reloadGen, reloadExt, reloadKeep, turnPhase, turnGen, closePhase,
        surfaceExt, surfaceGen, surfaceStale, reconcilePending, retiredRemovedLive
       >>

\* --- AraRuntime.aclose() ---
\* Closes admission, cancels active turn & background retire tasks, and awaits in-flight lifecycle tasks.
BeginClose ==
    /\ closePhase = "idle"
    /\ closed' = TRUE
    /\ closePhase' = "draining"
    /\ IF turnPhase = "active" THEN
         /\ turnPhase' = "done"
         /\ genRef' = [genRef EXCEPT ![turnGen] = @ - 1]
       ELSE
         UNCHANGED <<turnPhase, genRef>>
    /\ retirePhase' = [g \in Gens |-> IF retirePhase[g] = "waiting" THEN "done" ELSE retirePhase[g]]
    /\ reconcilePending' = [r \in Reloads |-> FALSE]
    /\ UNCHANGED <<
        currentGen, nextGenId, genExt, genRetired, genInRetiredMap, inflightGens,
        extState, startCount, hostGen, startedFlag, startPhase, startKeep,
        reloadPhase, reloadGen, reloadExt, reloadKeep, turnGen,
        surfaceExt, surfaceGen, surfaceStale, retiredRemovedLive
       >>

\* Only executes once every in-flight start()/request_reload() has finished or cancelled.
FinishClose ==
    /\ closePhase = "draining"
    /\ startPhase \in {"idle", "done", "cancelled"}
    /\ \A r \in Reloads : reloadPhase[r] \in {"idle", "done", "cancelled"}
    /\ LET toStop == ReferencedExts(0) IN
       /\ extState' = [e \in Exts |->
            IF e \in toStop /\ extState[e] = "running" THEN "stopped" ELSE extState[e]]
       /\ genInRetiredMap' = [g \in Gens |-> FALSE]
       /\ inflightGens' = {}
       /\ closePhase' = "done"
    /\ UNCHANGED <<
        currentGen, nextGenId, genExt, genRef, genRetired,
        retirePhase, startCount, hostGen, startedFlag, closed, startPhase, startKeep,
        reloadPhase, reloadGen, reloadExt, reloadKeep, turnPhase, turnGen,
        surfaceExt, surfaceGen, surfaceStale, reconcilePending, retiredRemovedLive
       >>

TerminalStutter ==
    /\ closePhase = "done"
    /\ startPhase \in {"idle", "done", "cancelled"}
    /\ \A r \in Reloads : reloadPhase[r] \in {"idle", "done", "cancelled"}
    /\ \A g \in Gens : retirePhase[g] \in {"idle", "done"}
    /\ UNCHANGED vars

Next ==
    \/ BeginStart
    \/ FinishStart
    \/ CancelStart
    \/ CommitStart
    \/ CleanupStartLoser
    \/ AcquireTurn
    \/ ReleaseTurn
    \/ \E e \in Exts : IssueOrUpdateSurface(e)
    \/ \E e \in Exts : RemoveSurface(e)
    \/ ForkSurface
    \/ \E r \in Reloads : ReconcileSurface(r)
    \/ \E r \in Reloads, reuse \in BOOLEAN : PrepareReload(r, reuse)
    \/ \E r \in Reloads : BeginReloadStart(r)
    \/ \E r \in Reloads : FinishReloadStart(r)
    \/ \E r \in Reloads : CancelReloadStart(r)
    \/ \E r \in Reloads : CommitReload(r)
    \/ \E r \in Reloads : CleanupReloadLoser(r)
    \/ \E g \in Gens : RunRetire(g)
    \/ BeginClose
    \/ FinishClose
    \/ TerminalStutter

\* Dispatch-only stuttering must not hide a lifecycle deadlock. Dispatch is
\* already allowed by the stuttering closure of Next.
Spec == Init /\ [][Next]_vars

\* --- Safety Invariants ---

\* 1. An active turn's leased extension lifespan is never stopped while leased (before shutdown).
NoActiveLifespanStopped ==
    (turnPhase = "active" /\ ~closed) => extState[genExt[turnGen]] = "running"

\* 2. After aclose() returns, no extension lifespan remains running or starting.
NoOrphanLifespanAfterClose ==
    (closePhase = "done") => \A e \in Exts : extState[e] \in {"unstarted", "stopped"}

\* 3. No LoadedExtension instance is started more than once.
NoDoubleStartOnSameExtension ==
    \A e \in Exts : startCount[e] <= 1

\* 4. When idle (no start/reload in flight and not closing), the active generation's host._generation_id matches currentGen.
ValidHostGenerationBinding ==
    (~closed
     /\ startedFlag
     /\ extState[genExt[currentGen]] = "running"
     /\ startPhase \in {"idle", "done", "cancelled"}
     /\ \A r \in Reloads : reloadPhase[r] \in {"idle", "done", "cancelled"})
    => hostGen[genExt[currentGen]] = currentGen

\* 5. Once all retired generations have drained and no start/reload is in flight, no non-current extension remains running.
NoLeakedRetiredLifespan ==
    (~closed
     /\ startPhase \in {"idle", "done", "cancelled"}
     /\ \A r \in Reloads : reloadPhase[r] \in {"idle", "done", "cancelled"}
     /\ \A g \in Gens : ~genInRetiredMap[g])
    => \A e \in Exts : (e # genExt[currentGen]) => extState[e] \in {"unstarted", "stopped"}

\* 6. Once reconciled and idle, every non-stale extension surface is owned by currentGen's running extension.
ValidSurfaceOwnership ==
    /\ ~retiredRemovedLive
    /\ ((surfaceExt = "none") <=> (surfaceGen = 0))
    /\ (~closed
        /\ startedFlag
        /\ startPhase \in {"idle", "done", "cancelled"}
        /\ \A r \in Reloads : ~reconcilePending[r] /\ reloadPhase[r] \in {"idle", "done", "cancelled"}
        /\ surfaceExt # "none"
        /\ ~surfaceStale)
       => (surfaceExt = genExt[currentGen] /\ surfaceGen = currentGen /\ extState[surfaceExt] = "running")

\* Check both directions, including warm reuse before generation re-stamping.
ValidActionDispatch ==
    IF closed THEN ~(ENABLED DispatchAction(TRUE))
    ELSE (ENABLED DispatchAction(TRUE)) =
         (\E e \in Exts : ~surfaceStale /\ surfaceExt = e /\
             genExt[currentGen] = e /\ extState[e] = "running")


====
