----------------------------- MODULE BotsWake -----------------------------
EXTENDS Naturals, FiniteSets

(*
 * Formal model of Ara Bots auto-wake coordination, non-overlapping routine
 * execution, and authorized/serialized Slack interactive handling in:
 *   - ara-core/src/ara/core/bots/peers.py (HubPeerBus._evaluate_and_schedule_wake, _run_wake)
 *   - ara-core/src/ara/core/bots/routines.py (RoutineScheduler.tick_once, run_now, _run_tracked)
 *   - ara-core/src/ara/core/slack/bridge.py (SlackBotBridge.handle_event, handle_interactive)
 *
 * Each action models one event-loop slice from resume through the next await.
 *)

CONSTANTS
    MaxMsgs,        \* Bound on peer messages sent (e.g. 2)
    MaxWakes,       \* Per-window wake rate limit (e.g. 2)
    SlackUsers,     \* e.g. {"alice", "bob"}
    AllowedUsers,   \* e.g. {"alice"}
    SlackClicks     \* Bounded set of interactive dedup tokens (e.g. {"c1", "c2"})

VARIABLES
    closed,             \* HubPeerBus._closed
    msgsSent,           \* Total eligible auto-wake peer messages sent (0..MaxMsgs)
    unread,             \* Number of un-taken messages in LocalPeerInbox (0..MaxMsgs)
    unwoken,            \* Unread messages that have not yet received a wake turn (0..MaxMsgs)
    waking,             \* Recipient currently in _waking_bots
    wakePhase,          \* "idle" | "running" | "drained" (after take_inbox, before finally)
    rewakePending,      \* Recipient recorded in _pending_rewake
    wakesUsed,          \* Tokens consumed in current rate-limit window (0..MaxWakes)
    routineActive,      \* Count of concurrent routine executions for one routine (0..2)
    slackSeen,          \* Deduplicated interactive tokens seen
    slackRunning,       \* Concurrent Slack turns on the same thread (0..2)
    slackExecutedBy,    \* Set of users whose interactive actions executed
    slackExecCount      \* [SlackClicks -> Nat]: executions per dedup token

vars == <<closed, msgsSent, unread, unwoken, waking, wakePhase, rewakePending, wakesUsed,
          routineActive, slackSeen, slackRunning, slackExecutedBy, slackExecCount>>

TypeOK ==
    /\ closed \in BOOLEAN
    /\ msgsSent \in 0..MaxMsgs
    /\ unread \in 0..MaxMsgs
    /\ unwoken \in 0..MaxMsgs
    /\ unwoken <= unread
    /\ waking \in BOOLEAN
    /\ wakePhase \in {"idle", "running", "drained"}
    /\ rewakePending \in BOOLEAN
    /\ wakesUsed \in 0..MaxWakes
    /\ routineActive \in 0..2
    /\ slackSeen \subseteq SlackClicks
    /\ slackRunning \in 0..2
    /\ slackExecutedBy \subseteq SlackUsers
    /\ slackExecCount \in [SlackClicks -> 0..2]

Init ==
    /\ closed = FALSE
    /\ msgsSent = 0
    /\ unread = 0
    /\ unwoken = 0
    /\ waking = FALSE
    /\ wakePhase = "idle"
    /\ rewakePending = FALSE
    /\ wakesUsed = 0
    /\ routineActive = 0
    /\ slackSeen = {}
    /\ slackRunning = 0
    /\ slackExecutedBy = {}
    /\ slackExecCount = [c \in SlackClicks |-> 0]

\* Peer message arrives under `auto` wake policy within hop limit.
PeerSend ==
    /\ ~closed
    /\ msgsSent < MaxMsgs
    /\ msgsSent' = msgsSent + 1
    /\ unread' = unread + 1
    /\ IF waking THEN
           /\ unwoken' = unwoken + 1
           /\ rewakePending' = TRUE
           /\ UNCHANGED <<waking, wakePhase, wakesUsed>>
       ELSE IF wakesUsed < MaxWakes THEN
           /\ waking' = TRUE
           /\ wakePhase' = "running"
           /\ wakesUsed' = wakesUsed + 1
           /\ unwoken' = 0
           /\ UNCHANGED rewakePending
       ELSE
           /\ unwoken' = unwoken + 1
           /\ UNCHANGED <<waking, wakePhase, rewakePending, wakesUsed>>
    /\ UNCHANGED <<closed, routineActive, slackSeen, slackRunning, slackExecutedBy, slackExecCount>>

\* Active wake turn calls `take_inbox()`, consuming all currently queued inbox messages.
TakeInbox ==
    /\ waking
    /\ wakePhase = "running"
    /\ unread' = 0
    /\ unwoken' = 0
    /\ wakePhase' = "drained"
    /\ UNCHANGED <<closed, msgsSent, waking, rewakePending, wakesUsed,
                   routineActive, slackSeen, slackRunning, slackExecutedBy, slackExecCount>>

\* `_run_wake` finishes: discards `_waking_bots`, checks `_pending_rewake` + `inbox.pending()`.
WakeComplete ==
    /\ waking
    /\ IF rewakePending /\ ~closed /\ unread > 0 /\ wakesUsed < MaxWakes THEN
           /\ waking' = TRUE
           /\ wakePhase' = "running"
           /\ rewakePending' = FALSE
           /\ wakesUsed' = wakesUsed + 1
           /\ unwoken' = 0
       ELSE
           /\ waking' = FALSE
           /\ wakePhase' = "idle"
           /\ rewakePending' = FALSE
           /\ UNCHANGED <<wakesUsed, unwoken>>
    /\ UNCHANGED <<closed, msgsSent, unread, routineActive, slackSeen, slackRunning, slackExecutedBy, slackExecCount>>

\* RoutineScheduler.tick_once checks `routine.id not in self._in_flight`.
RoutineTickStart ==
    /\ ~closed
    /\ routineActive = 0
    /\ routineActive' = routineActive + 1
    /\ UNCHANGED <<closed, msgsSent, unread, unwoken, waking, wakePhase, rewakePending, wakesUsed,
                   slackSeen, slackRunning, slackExecutedBy, slackExecCount>>

\* RoutineScheduler.run_now ALSO checks `routine.id not in self._in_flight`.
RoutineRunNowStart ==
    /\ ~closed
    /\ routineActive = 0
    /\ routineActive' = routineActive + 1
    /\ UNCHANGED <<closed, msgsSent, unread, unwoken, waking, wakePhase, rewakePending, wakesUsed,
                   slackSeen, slackRunning, slackExecutedBy, slackExecCount>>

RoutineFinish ==
    /\ routineActive > 0
    /\ routineActive' = routineActive - 1
    /\ UNCHANGED <<closed, msgsSent, unread, unwoken, waking, wakePhase, rewakePending, wakesUsed,
                   slackSeen, slackRunning, slackExecutedBy, slackExecCount>>

\* SlackBotBridge.handle_interactive: ACL check + dedup + per-thread lock acquisition.
SlackInteractiveStart(u, tok) ==
    /\ ~closed
    /\ u \in AllowedUsers
    /\ tok \notin slackSeen
    /\ slackRunning = 0
    /\ slackSeen' = slackSeen \cup {tok}
    /\ slackRunning' = slackRunning + 1
    /\ slackExecutedBy' = slackExecutedBy \cup {u}
    /\ slackExecCount' = [slackExecCount EXCEPT ![tok] = @ + 1]
    /\ UNCHANGED <<closed, msgsSent, unread, unwoken, waking, wakePhase, rewakePending, wakesUsed, routineActive>>

SlackTurnFinish ==
    /\ slackRunning > 0
    /\ slackRunning' = slackRunning - 1
    /\ UNCHANGED <<closed, msgsSent, unread, unwoken, waking, wakePhase, rewakePending, wakesUsed,
                   routineActive, slackSeen, slackExecutedBy, slackExecCount>>

Close ==
    /\ ~closed
    /\ closed' = TRUE
    /\ rewakePending' = FALSE
    /\ UNCHANGED <<msgsSent, unread, unwoken, waking, wakePhase, wakesUsed,
                   routineActive, slackSeen, slackRunning, slackExecutedBy, slackExecCount>>

TerminalStutter ==
    /\ closed /\ ~waking /\ routineActive = 0 /\ slackRunning = 0
    /\ UNCHANGED vars

Next ==
    \/ PeerSend
    \/ TakeInbox
    \/ WakeComplete
    \/ RoutineTickStart
    \/ RoutineRunNowStart
    \/ RoutineFinish
    \/ \E u \in SlackUsers, tok \in SlackClicks : SlackInteractiveStart(u, tok)
    \/ SlackTurnFinish
    \/ Close
    \/ TerminalStutter

Spec == Init /\ [][Next]_vars

\* Safety invariants:
\* 1. No eligible auto-wake message is stranded without a wake attempt while open and within rate limit.
NoLostWakeup ==
    (~closed /\ ~waking /\ unwoken > 0 /\ wakesUsed < MaxWakes) => FALSE

\* 2. `tick_once` and `run_now` can never execute the same routine concurrently.
SingleActiveRoutine == routineActive <= 1

\* 3. Only allowed Slack users execute interactive actions, at most once per token, serialized per thread.
AuthorizedSerializedSlack ==
    /\ slackExecutedBy \subseteq AllowedUsers
    /\ \A tok \in SlackClicks : slackExecCount[tok] <= 1
    /\ slackRunning <= 1

=============================================================================
