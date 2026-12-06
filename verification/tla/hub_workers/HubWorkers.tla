----------------------------- MODULE HubWorkers -----------------------------
EXTENDS FiniteSets, Naturals, Sequences

\* ara-core/src/ara/core/hub.py, http/middleware.py, and http/routes_runtime.py admission and worker shutdown.
\* One registered non-primary subprocess project, two one-shot ensure calls,
\* one external stop, one close. The ensure caller ID names its own process.
\* Actions follow inline code to the next suspension or return. Unchanged
\* scheduling delays, timer retries and transport internals are projected out.

Callers == {1, 2}
None == 0
Stopper == 3
Closer == 4
Reaper == 5
Finished == {"done", "cancelled"}
Live == {"alive", "termSent", "killSent"}
Polling == {"probe", "sleep", "stderr"}
Cleanup == {"cancelReap", "errorReap"}

VARIABLES caller, owner, queue, proc, registered, reaping, interrupts,
          stop, stopTarget, restarted, close, closeTarget,
          leases, childBusy, draining, reapPhase, reapTarget, passiveSub

startup == <<caller, proc, registered, reaping, interrupts>>
lock == <<owner, queue>>
stopping == <<stop, stopTarget, restarted>>
closing == <<close, closeTarget>>
idleProtocol == <<leases, childBusy, draining, reapPhase, reapTarget, passiveSub>>
vars == <<startup, lock, stopping, closing, idleProtocol>>

Init ==
    /\ caller = [c \in Callers |-> "idle"]
    /\ owner = None
    /\ queue = <<>>
    /\ proc = [c \in Callers |-> "absent"]
    /\ registered = None
    /\ reaping = [c \in Callers |-> "none"]
    /\ interrupts = [c \in Callers |-> 0]
    /\ stop = "idle"
    /\ stopTarget = None
    /\ restarted = FALSE
    /\ close = "idle"
    /\ closeTarget = None
    /\ leases = {}
    /\ childBusy = FALSE
    /\ draining = FALSE
    /\ reapPhase = "idle"
    /\ reapTarget = None
    /\ passiveSub = "idle"

\* _lock_for 212–217; Python asyncio.Lock admits waiters FIFO, including
\* during handoff when the lock is unlocked but the queue is nonempty.
CanEnter == owner = None /\ queue = <<>>
AtHead(t) == owner = None /\ queue # <<>> /\ Head(queue) = t

\* ChildWorker.is_alive 105–108 uses the observed returncode. A signalled
\* subprocess without a returncode is still live.
RegisteredLive == registered # None /\ proc[registered] \in Live

\* ensure_worker 227–260 rechecks close/live after acquiring the lock.
\* Startup bookkeeping, allocation and process setup (72–75, 242–254,
\* 284–335) run inline up to the shielded create await at 337.
EnterEnsure(c) ==
    IF close # "idle" \/ RegisteredLive
    THEN /\ caller' = [caller EXCEPT ![c] = "done"]
         /\ owner' = None
    ELSE /\ caller' = [caller EXCEPT ![c] = "spawn"]
         /\ owner' = c

StartEnsure ==
    \E c \in Callers:
        /\ caller[c] = "idle"
        /\ close = "idle"  \* Closed requests fail inline at 221–222 with no state change.
        /\ IF CanEnter
           THEN /\ EnterEnsure(c)
                /\ UNCHANGED queue
           ELSE /\ caller' = [caller EXCEPT ![c] = "lock"]
                /\ queue' = Append(queue, c)
                /\ UNCHANGED owner
        /\ restarted' = (restarted \/ (stop # "idle"))
        /\ UNCHANGED <<proc, registered, reaping, interrupts, stop, stopTarget, closing>>

AcquireEnsure ==
    \E c \in Callers:
        /\ caller[c] = "lock"
        /\ AtHead(c)
        /\ EnterEnsure(c)
        /\ queue' = Tail(queue)
        /\ UNCHANGED <<proc, registered, reaping, interrupts, stopping, closing>>

\* Cancellation of the lock await at 227 removes the caller from the queue.
CancelLockWait ==
    \E c \in Callers:
        /\ caller[c] = "lock"
        /\ caller' = [caller EXCEPT ![c] = "cancelled"]
        /\ queue' = SelectSeq(queue, LAMBDA t: t # c)
        /\ UNCHANGED <<owner, proc, registered, reaping, interrupts, stopping, closing>>

\* The create task (329–337, 339–344) can create the OS child even while
\* the ensure caller drains that task after cancellation.
CompleteCreate ==
    \E c \in Callers:
        /\ caller[c] \in {"spawn", "drain"}
        /\ proc[c] = "absent"
        /\ proc' \in {[proc EXCEPT ![c] = outcome] : outcome \in {"alive", "createFailed"}}
        /\ UNCHANGED <<caller, lock, registered, reaping, interrupts, stopping, closing>>

\* The event loop observes a returncode independently of the caller
\* (105–108, 358, 400–420).
ObserveExit ==
    \E c \in Callers:
        /\ proc[c] \in Live
        /\ proc' = [proc EXCEPT ![c] = "exited"]
        /\ UNCHANGED <<caller, lock, registered, reaping, interrupts, stopping, closing>>

\* First cancellation at 337 schedules reap_spawn and begins the protected
\* join at 339–347. Covers both direct cancellation and shutdown (618–619).
CancelShieldedCreate ==
    \E c \in Callers:
        /\ caller[c] = "spawn"
        /\ caller' = [caller EXCEPT ![c] = "drain"]
        /\ UNCHANGED <<lock, proc, registered, reaping, interrupts, stopping, closing>>

\* Awaiting the create task at 337 or the drain at 341–347 observes failure.
\* The drain catches the creation error and the owner propagates cancellation.
ResumeFailedCreate ==
    \E c \in Callers:
        /\ proc[c] = "createFailed"
        /\ \/ caller[c] = "drain"
           \/ caller[c] = "spawn" /\ close = "idle"
        /\ caller' = [caller EXCEPT ![c] = IF @ = "drain" THEN "cancelled" ELSE "done"]
        /\ owner' = None
        /\ UNCHANGED <<queue, proc, registered, reaping, interrupts, stopping, closing>>

PollPhase(c) == IF proc[c] = "exited" THEN "stderr" ELSE "probe"

\* Normal startup at 337, 348–377, or retry after the sleep at 377. Pending
\* shutdown cancellation takes the cancellation branch before normal resume.
PollHealth ==
    \E c \in Callers:
        /\ \/ caller[c] = "spawn" /\ proc[c] \in {"alive", "exited"}
           \/ caller[c] = "sleep"
        /\ close = "idle"
        /\ caller' = [caller EXCEPT ![c] = PollPhase(c)]
        /\ UNCHANGED <<lock, proc, registered, reaping, interrupts, stopping, closing>>

\* A failed or non-200 health GET enters the sleep at 372–377.
HealthMiss ==
    \E c \in Callers:
        /\ caller[c] = "probe"
        /\ close = "idle"
        /\ caller' = [caller EXCEPT ![c] = "sleep"]
        /\ UNCHANGED <<lock, proc, registered, reaping, interrupts, stopping, closing>>

\* A startup failure, cancellation or closed-publication guard schedules
\* a reaper (255–257, 380–382, 393–395). The owner waits in _finish_cleanup.
QueueReap(c, phase) ==
    /\ caller' = [caller EXCEPT ![c] = phase]
    /\ reaping' = [reaping EXCEPT ![c] = "scheduled"]

\* A health 200 and publication run in one turn (372–374, 254–270).
\* If the health await returns successfully despite a cancellation request,
\* the closed guard still routes the child to the reaper before lock release.
HealthReady ==
    \E c \in Callers:
        /\ caller[c] = "probe"
        /\ IF close = "idle"
           THEN /\ caller' = [caller EXCEPT ![c] = "done"]
                /\ registered' = c
                /\ owner' = None
                /\ UNCHANGED reaping
           ELSE /\ QueueReap(c, "errorReap")
                /\ UNCHANGED <<registered, owner>>
        /\ UNCHANGED <<queue, proc, interrupts, stopping, closing>>

\* Deliver cancellation at stderr, health or sleep awaits (362, 372, 377).
CancelPolling ==
    \E c \in Callers:
        /\ caller[c] \in Polling
        /\ QueueReap(c, "cancelReap")
        /\ UNCHANGED <<lock, proc, registered, interrupts, stopping, closing>>

\* Stderr collection completes after early exit or the health deadline
\* expires on resuming the polling sleep (358–369, 377–382).
FailPolling ==
    \E c \in Callers:
        /\ caller[c] \in {"stderr", "sleep"}
        /\ close = "idle"
        /\ QueueReap(c, "errorReap")
        /\ UNCHANGED <<lock, proc, registered, interrupts, stopping, closing>>

\* stop_worker 387–395: pop under the lock, then schedule a reaper and join
\* it without releasing the lock. A stale registered worker still gets a wait.
EnterStop(t) ==
    /\ registered' = None
    /\ IF registered = None
       THEN /\ owner' = None
            /\ UNCHANGED reaping
       ELSE /\ owner' = t
            /\ reaping' = [reaping EXCEPT ![registered] = "scheduled"]
    /\ IF t = Stopper
       THEN /\ stopTarget' = registered
            /\ stop' = IF registered = None THEN "done" ELSE "reap"
            /\ UNCHANGED closing
       ELSE /\ closeTarget' = registered
            /\ close' = IF registered = None THEN "http" ELSE "reap"
            /\ UNCHANGED <<stop, stopTarget>>

StartStop ==
    /\ stop = "idle"
    /\ IF CanEnter
       THEN /\ EnterStop(Stopper)
            /\ UNCHANGED queue
       ELSE /\ stop' = "lock"
            /\ queue' = Append(queue, Stopper)
            /\ UNCHANGED <<owner, registered, reaping, stopTarget, closing>>
    /\ UNCHANGED <<caller, proc, interrupts, restarted>>

\* aclose 615–621: block admission, cancel the current startup if any,
\* then schedule the sweep. Delivery occurs at the startup's next resume.
StartClose ==
    /\ close = "idle"
    /\ close' = "dispatch"
    /\ UNCHANGED <<startup, lock, stopping, closeTarget>>

\* _close_workers 623–626: snapshot known project IDs. For this one-project
\* model, no ensure or stop admitted yet means the gather is empty.
DispatchClose ==
    /\ close = "dispatch" /\ reapPhase = "idle"
    /\ close' = IF stop = "idle" /\ (\A c \in Callers: caller[c] = "idle")
                THEN "http" ELSE "sweep"
    /\ UNCHANGED <<startup, lock, stopping, closeTarget>>

StartCloseSweep ==
    /\ close = "sweep"
    /\ IF CanEnter
       THEN /\ EnterStop(Closer)
            /\ UNCHANGED queue
       ELSE /\ close' = "lock"
            /\ queue' = Append(queue, Closer)
            /\ UNCHANGED <<owner, registered, reaping, closeTarget, stop, stopTarget>>
    /\ UNCHANGED <<caller, proc, interrupts, restarted>>

AcquireStop ==
    \E t \in {Stopper, Closer}:
        /\ AtHead(t)
        /\ EnterStop(t)
        /\ queue' = Tail(queue)
        /\ UNCHANGED <<caller, proc, interrupts, restarted>>

\* The reaper task starts at 344 or 395. If the process already exited,
\* proc.wait() at 405 returns inline. Otherwise it suspends after SIGTERM.
StartReaper ==
    \E c \in Callers:
        /\ \/ reaping[c] = "scheduled"
           \/ caller[c] = "drain" /\ proc[c] \in {"alive", "exited"} /\ reaping[c] = "none"
        /\ proc' = [proc EXCEPT ![c] = IF @ \in Live THEN "termSent" ELSE @]
        /\ reaping' = [reaping EXCEPT ![c] = IF proc[c] \in Live THEN "termWait" ELSE "done"]
        /\ caller' = IF caller[c] = "drain" THEN [caller EXCEPT ![c] = "cancelReap"] ELSE caller
        /\ UNCHANGED <<lock, registered, interrupts, stopping, closing>>

\* The first wait times out while returncode is still None (405–411).
EscalateReap ==
    \E c \in Callers:
        /\ reaping[c] = "termWait"
        /\ proc[c] = "termSent"
        /\ proc' = [proc EXCEPT ![c] = "killSent"]
        /\ reaping' = [reaping EXCEPT ![c] = "killWait"]
        /\ UNCHANGED <<caller, lock, registered, interrupts, stopping, closing>>

\* Wait completes once exit is observed (405 or 414–420). Repeated
\* post-kill timeouts while returncode is None preserve this state.
FinishReap ==
    \E c \in Callers:
        /\ reaping[c] \in {"termWait", "killWait"}
        /\ proc[c] = "exited"
        /\ reaping' = [reaping EXCEPT ![c] = "done"]
        /\ UNCHANGED <<caller, lock, proc, registered, interrupts, stopping, closing>>

\* _finish_cleanup 78–89 catches repeated direct cancellation at the shield
\* await and rejoins the same task. Two extra deliveries are retained; more
\* have the same effect. A cancelled error cleanup propagates cancellation.
InterruptCleanup ==
    \E c \in Callers:
        /\ caller[c] \in Cleanup \cup {"drain"}
        /\ interrupts[c] < 2
        /\ interrupts' = [interrupts EXCEPT ![c] = @ + 1]
        /\ caller' = [caller EXCEPT ![c] = IF @ = "errorReap" THEN "cancelReap" ELSE @]
        /\ UNCHANGED <<lock, proc, registered, reaping, stopping, closing>>

\* The join returns or rethrows after task.result() (87–89). Ensure's
\* finally (269–282) and the project lock exit (227 or 388) are inline.
JoinReaper ==
    \E c \in Callers:
        /\ reaping[c] = "done"
        /\ \/ /\ owner = c /\ caller[c] \in Cleanup
              /\ caller' = [caller EXCEPT ![c] = IF @ = "cancelReap" THEN "cancelled" ELSE "done"]
              /\ UNCHANGED <<stop, close>>
           \/ /\ owner = Stopper /\ stop = "reap" /\ stopTarget = c
              /\ stop' = "done"
              /\ UNCHANGED <<caller, close>>
           \/ /\ owner = Closer /\ close = "reap" /\ closeTarget = c
              /\ close' = "http"
              /\ UNCHANGED <<caller, stop>>
        /\ owner' = None
        /\ UNCHANGED <<queue, proc, registered, reaping, interrupts, stopTarget, restarted, closeTarget>>

\* HTTP close follows gather at 625–626. "http" projects the gather resume,
\* HTTP transport shutdown, and aclose's protected join onto this completion.
FinishClose ==
    /\ close = "http"
    /\ close' = "done"
    /\ UNCHANGED <<startup, lock, stopping, closeTarget>>

\* Harness only: no-op after all admitted calls and shutdown have returned.
Terminal ==
    /\ close = "done"
    /\ stop \in {"idle", "done"}
    /\ \A c \in Callers: caller[c] \in Finished \cup {"idle"}

TerminalStutter == Terminal /\ UNCHANGED vars

LifecycleNext ==
    \/ StartEnsure \/ AcquireEnsure \/ CancelLockWait
    \/ CompleteCreate \/ ObserveExit \/ CancelShieldedCreate \/ ResumeFailedCreate
    \/ PollHealth \/ HealthMiss \/ HealthReady \/ CancelPolling \/ FailPolling
    \/ StartStop \/ StartClose \/ DispatchClose \/ StartCloseSweep \/ AcquireStop
    \/ StartReaper \/ EscalateReap \/ FinishReap \/ InterruptCleanup \/ JoinReaper
    \/ FinishClose

\* An additional active request against a published worker. Admission shares
\* the same project lock and can consume a lease only on the live identity.
AdmitLease ==
    /\ CanEnter /\ RegisteredLive /\ close = "idle" /\ ~draining
    /\ registered \notin leases
    /\ leases' = leases \cup {registered}
    /\ UNCHANGED <<startup, lock, stopping, closing, childBusy,
                   draining, reapPhase, reapTarget, passiveSub>>

ReleaseLease ==
    \E c \in leases:
        /\ leases' = leases \ {c}
        /\ UNCHANGED <<startup, lock, stopping, closing, childBusy,
                       draining, reapPhase, reapTarget, passiveSub>>

\* Detached work can outlive the initiating HTTP response. The child drain
\* route tests its own busy state under the same event-loop slice as draining.
ChangeChildBusy ==
    /\ RegisteredLive /\ reapPhase # "reap"
    /\ childBusy' = ~childBusy
    /\ UNCHANGED <<startup, lock, stopping, closing, leases,
                   draining, reapPhase, reapTarget, passiveSub>>

EnterReap ==
    IF RegisteredLive /\ registered \notin leases /\ close = "idle"
    THEN /\ owner' = Reaper
         /\ draining' = TRUE
         /\ reapTarget' = registered
         /\ reapPhase' = "admission"
    ELSE /\ owner' = None /\ reapPhase' = "idle"
         /\ UNCHANGED <<draining, reapTarget>>

\* A timer tick projects elapsed monotonic time. StartReap may enqueue
\* behind other project operations, so admission rechecks lease eligibility.
StartReap ==
    /\ close = "idle" /\ reapPhase = "idle" /\ RegisteredLive
    /\ IF CanEnter
       THEN /\ EnterReap /\ UNCHANGED queue
            /\ registered \notin leases
       ELSE /\ reapPhase' = "lock"
            /\ queue' = Append(queue, Reaper)
            /\ UNCHANGED <<owner, draining, reapTarget>>
    /\ UNCHANGED <<startup, stopping, closing, leases, childBusy, passiveSub>>

AcquireReap ==
    /\ reapPhase = "lock" /\ AtHead(Reaper) /\ close = "idle"
    /\ EnterReap
    /\ queue' = Tail(queue)
    /\ UNCHANGED <<startup, stopping, closing, leases, childBusy, passiveSub>>

DrainAccept ==
    /\ reapPhase = "admission" /\ ~childBusy
    /\ registered' = None
    /\ reaping' = [reaping EXCEPT ![reapTarget] = "scheduled"]
    /\ reapPhase' = "reap"
    /\ UNCHANGED <<caller, proc, interrupts, lock, stopping, closing,
                   leases, childBusy, draining, reapTarget, passiveSub>>

DrainRefuse ==
    /\ reapPhase = "admission"
    /\ childBusy \lor ~RegisteredLive
    /\ owner' = None
    /\ draining' = FALSE
    /\ reapPhase' = "idle"
    /\ reapTarget' = None
    /\ UNCHANGED <<startup, queue, stopping, closing, leases, childBusy, passiveSub>>

FinishIdleReap ==
    /\ reapPhase = "reap" /\ reaping[reapTarget] = "done"
    /\ owner' = None
    /\ draining' = FALSE
    /\ reapPhase' = "idle"
    /\ reapTarget' = None
    /\ UNCHANGED <<startup, queue, stopping, closing, leases, childBusy, passiveSub>>

CancelDrainOnClose ==
    /\ close = "dispatch"
    /\ reapPhase \in {"lock", "admission"}
    /\ owner' = IF owner = Reaper THEN None ELSE owner
    /\ queue' = SelectSeq(queue, LAMBDA t: t # Reaper)
    /\ draining' = FALSE
    /\ reapPhase' = "idle"
    /\ reapTarget' = None
    /\ UNCHANGED <<startup, stopping, closing, leases, childBusy, passiveSub>>

StartPassiveSub ==
    /\ close = "idle" /\ ~RegisteredLive /\ passiveSub = "idle"
    /\ passiveSub' = "waiting"
    /\ UNCHANGED <<startup, lock, stopping, closing, leases, childBusy,
                   draining, reapPhase, reapTarget>>

WakePassiveSub ==
    /\ passiveSub = "waiting" /\ (RegisteredLive \/ close # "idle")
    /\ passiveSub' = "done"
    /\ UNCHANGED <<startup, lock, stopping, closing, leases, childBusy,
                   draining, reapPhase, reapTarget>>

Next ==
    \/ /\ LifecycleNext
       /\ childBusy' = IF registered' # registered THEN FALSE ELSE childBusy
       /\ UNCHANGED <<leases, draining, reapPhase, reapTarget, passiveSub>>
    \/ AdmitLease \/ ReleaseLease \/ ChangeChildBusy
    \/ StartReap \/ AcquireReap \/ DrainAccept \/ DrainRefuse
    \/ FinishIdleReap \/ CancelDrainOnClose
    \/ StartPassiveSub \/ WakePassiveSub \/ TerminalStutter

NoIdleReapWhileLeased == reapPhase = "reap" => reapTarget \notin leases
NoIdleReapWhileChildBusy == reapPhase = "reap" => ~childBusy
NoLeaseOnDrainedWorker == draining => reapTarget \notin leases
PassiveNeverSpawns ==
    passiveSub = "waiting" /\ (\A c \in Callers: caller[c] = "idle")
        => (\A c \in Callers: proc[c] = "absent")

LiveProcesses == {c \in Callers : proc[c] \in Live}

SingleLiveWorkerPerProject == Cardinality(LiveProcesses) <= 1
NoOrphanAfterClose == close = "done" => LiveProcesses = {}
NoOrphanAfterStop == (stop = "done" /\ ~restarted) => LiveProcesses = {}
\* The caller's own process is private until HealthReady; a cancelled
\* invocation never publishes it or hands it to a different ensure caller.
NoOrphanAfterCancelledSpawn ==
    \A c \in Callers: caller[c] = "cancelled" => c \notin LiveProcesses
=============================================================================
