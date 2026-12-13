---------------------------- MODULE FastMCPBridge ----------------------------
EXTENDS Naturals, Sequences

Calls == 1..3
TurnOf(c) == IF c = 3 THEN 2 ELSE 1
TurnCalls(t) == {c \in Calls : TurnOf(c) = t}
\* All calls have the same tool name. Calls 1 and 3 also have the same arguments.
Key(c) == IF c = 2 THEN 2 ELSE 1
Cancelled == 4
Empty == [c \in Calls |-> "none"]
Members(s) == {s[i] : i \in DOMAIN s}

VARIABLES backend, turn, phase, active, event, queue, step, http, outcome, waiters, early
vars == <<backend, turn, phase, active, event, queue, step, http, outcome, waiters, early>>
handoff == <<active, http, outcome, waiters, early>>
stream == <<event, queue, step>>

Init ==
    /\ backend \in {"claude", "acp"}
    /\ turn = 0 /\ phase = "new" /\ active = FALSE
    /\ event = Empty /\ queue = <<>> /\ step = {}
    /\ http = Empty /\ outcome = [c \in Calls |-> 0]
    /\ waiters = <<>> /\ early = <<>>

\* _start_server creates the serve task and first awaits readiness.
StartServer ==
    /\ phase \in {"new", "reset"} /\ turn < 2
    /\ phase' = "starting"
    /\ UNCHANGED <<backend, turn, handoff, stream>>

\* Bridge startup returns. The provider enters connect or the ACP setup sequence.
ServerReady ==
    /\ phase = "starting"
    /\ phase' = "connecting"
    /\ UNCHANGED <<backend, turn, handoff, stream>>

\* Connect / ACP new_session has returned and the provider can submit a prompt.
ConnectBackend ==
    /\ phase = "connecting"
    /\ phase' = "idle"
    /\ UNCHANGED <<backend, turn, handoff, stream>>

\* begin_turn and await Claude query, or schedule the ACP prompt task.
SubmitPrompt ==
    /\ phase = "idle" /\ turn < 2
    /\ phase' = "submitting" /\ turn' = turn + 1 /\ active' = TRUE
    /\ UNCHANGED <<backend, stream, http, outcome, waiters, early>>

\* Claude query returns and the pump is scheduled; ACP reaches conn.prompt.
StartPump ==
    /\ phase = "submitting"
    /\ phase' = "running"
    /\ UNCHANGED <<backend, turn, handoff, stream>>

\* A Claude AssistantMessage is one batch. An ACP session_update emits one tool.
\* expect_call + put on the unbounded queue + put boundary share a scheduling slice.
EmitTool(batch) ==
    /\ phase = "running" /\ active
    /\ batch /= {} /\ batch \subseteq TurnCalls(turn)
    /\ backend = "acp" => \E c \in Calls : batch = {c}
    /\ \A c \in batch : event[c] = "none"
    /\ event' = [c \in Calls |-> IF c \in batch THEN "queued" ELSE event[c]]
    /\ queue' = Append(queue, batch)
    /\ UNCHANGED <<backend, turn, phase, step, handoff>>

\* The streamed iterator consumes the next tool batch and returns at its boundary.
ReadTool ==
    /\ phase = "running" /\ step = {} /\ Len(queue) > 0
    /\ step' = Head(queue) /\ queue' = Tail(queue)
    /\ event' = [c \in Calls |-> IF c \in step' THEN "read" ELSE event[c]]
    /\ UNCHANGED <<backend, turn, phase, handoff>>

\* Bearer middleware captures the current prompt at request ingress. TurnOf(c)
\* represents that captured identity, retained even while decoding is suspended.
EnterHttp(c) ==
    /\ phase \in {"submitting", "running"} /\ active
    /\ c \in TurnCalls(turn) /\ http[c] = "none"
    /\ http' = [http EXCEPT ![c] = "ingress"]
    /\ UNCHANGED <<backend, turn, phase, active, stream, outcome, waiters, early>>

Matching(c, seq) == {i \in DOMAIN seq : Key(seq[i]) = Key(c)}
Match(c, seq) == CHOOSE i \in Matching(c, seq) : TRUE
Remove(seq, i) == SubSeq(seq, 1, i - 1) \o SubSeq(seq, i + 1, Len(seq))

\* _await_tool_result has three atomic paths before any await: reject a retired
\* generation, take the result already in its slot, or enqueue and await a future.
WaitForResult(c) ==
    /\ http[c] = "ingress"
    /\ IF ~active \/ TurnOf(c) /= turn
          THEN /\ http' = [http EXCEPT ![c] = "retired"]
               /\ outcome' = [outcome EXCEPT ![c] = Cancelled]
               /\ UNCHANGED <<waiters, early>>
          ELSE IF Matching(c, early) = {}
                  THEN /\ waiters' = Append(waiters, c) /\ early' = early
                       /\ http' = [http EXCEPT ![c] = "waiting"]
                       /\ UNCHANGED outcome
                  ELSE LET i == Match(c, early) IN
                       /\ early' = Remove(early, i) /\ waiters' = waiters
                       /\ http' = [http EXCEPT ![c] =
                             IF active /\ TurnOf(c) = turn THEN "returned" ELSE "retired"]
                       /\ outcome' = [outcome EXCEPT ![c] = early[i]]
    /\ UNCHANGED <<backend, turn, phase, active, stream>>

\* start_or_resume_step receives returns for the batch handed to Pydantic AI.
\* Effort is a prompt setting. A changed effort on a continuation neither
\* resets Claude nor awaits ACP configuration before Deliver. The HTTP gate
\* test test_effort_change_preserves_suspended_tool_call checks both backends.
\* deliver_tool_results is synchronous. Each ID identifies one distinct key.
Deliver ==
    /\ phase = "running" /\ active /\ step /= {}
    /\ LET paired == {w \in Members(waiters) :
                                   \E r \in step : Key(r) = Key(w)}
           unmatched == {r \in step : Matching(r, waiters) = {}}
           ordered == SelectSeq(<<1, 2, 3>>, LAMBDA r : r \in unmatched)
       IN /\ early' = early \o ordered
          /\ waiters' = SelectSeq(waiters, LAMBDA w : w \notin paired)
          /\ http' = [c \in Calls |-> IF c \in paired THEN "assigned" ELSE http[c]]
          /\ outcome' = [c \in Calls |-> IF c \in paired
                                         THEN CHOOSE r \in step : Key(r) = Key(c)
                                         ELSE outcome[c]]
    /\ event' = [c \in Calls |-> IF c \in step THEN "delivered" ELSE event[c]]
    /\ step' = {}
    /\ UNCHANGED <<backend, turn, phase, active, queue>>

\* A future wakes the HTTP handler. Revocation can replace an assigned result
\* until the suspended handler resumes and returns it.
ReturnHttp(c) ==
    /\ http[c] = "assigned"
    /\ http' = [http EXCEPT ![c] = IF active /\ TurnOf(c) = turn THEN "returned" ELSE "retired"]
    /\ UNCHANGED <<backend, turn, phase, active, stream, outcome, waiters, early>>

Revoked == {c \in Calls : http[c] \in {"waiting", "assigned"}}

Revoke ==
    /\ active' = FALSE
    /\ http' = [c \in Calls |-> IF c \in Revoked THEN "assigned" ELSE http[c]]
    /\ outcome' = [c \in Calls |-> IF c \in Revoked THEN Cancelled ELSE outcome[c]]
    /\ waiters' = <<>> /\ early' = <<>>

\* HTTP cancellation is delivered at await call.waiter. It revokes the active
\* generation immediately even if the provider has not reported a failure.
CancelHttp(c) ==
    /\ active /\ http[c] \in {"waiting", "assigned"} /\ c \in TurnCalls(turn)
    /\ active' = FALSE /\ waiters' = <<>> /\ early' = <<>>
    /\ http' = [i \in Calls |-> IF i = c THEN "returned"
                                 ELSE IF i \in Revoked THEN "assigned" ELSE http[i]]
    /\ outcome' = [i \in Calls |-> IF i \in Revoked THEN Cancelled ELSE outcome[i]]
    /\ UNCHANGED <<backend, turn, phase, stream>>

\* A duplicate key is already observable at expect_call or _await_tool_result.
\* This models the abort, independently of result ordering for distinct keys.
RejectAmbiguous(onEvent) ==
    /\ phase = "running" /\ active
    /\ \E c \in TurnCalls(turn) :
          event[c] \in {"queued", "read"} \/ http[c] \in {"waiting", "assigned"}
    /\ phase' = IF onEvent /\ backend = "claude" THEN "dirty" ELSE phase
    /\ Revoke
    /\ UNCHANGED <<backend, turn, stream>>

\* A successful ResultMessage / ACP prompt reply can reuse the backend only when
\* the completed tool handoff has left no slots. A failure or incomplete handoff
\* closes admission before publishing the terminal boundary or exception.
CompleteTurn ==
    /\ phase = "running" /\ active /\ queue = <<>> /\ step = {}
    /\ \A c \in TurnCalls(turn) :
           (event[c] = "none" /\ http[c] = "none") \/ http[c] = "returned"
    /\ phase' = "idle"
    /\ Revoke
    /\ UNCHANGED <<backend, turn, stream>>

FailTurn ==
    /\ phase = "running"
    /\ phase' = "dirty"
    /\ Revoke
    /\ UNCHANGED <<backend, turn, stream>>

\* close_stream() synchronously marks _needs_reconnect and revokes the active turn
\* before awaiting cooperative interrupt/cancel and enqueueing StreamCancelled.
CancelStream ==
    /\ phase \in {"submitting", "running"}
    /\ phase' = "dirty"
    /\ Revoke
    /\ UNCHANGED <<backend, turn, stream>>

\* reset on abandonment, startup cancellation, prompt submission error, or close.
\* cancel_pending is synchronous, then reset joins the cancelled pump if present.
BeginReset ==
    /\ phase \in {"starting", "connecting", "idle", "submitting", "running", "dirty"}
    /\ phase' = "joining"
    /\ Revoke
    /\ UNCHANGED <<backend, turn, stream>>

\* Finish joining and drain queued events before awaiting disconnect / stack.aclose.
JoinPump ==
    /\ phase = "joining"
    /\ phase' = "disconnecting"
    /\ queue' = <<>> /\ step' = {}
    /\ event' = [c \in Calls |-> IF event[c] = "queued" THEN "discarded" ELSE event[c]]
    /\ UNCHANGED <<backend, turn, handoff>>

\* Bridge stop again revokes admission and awaits the Uvicorn task.
BeginStop ==
    /\ phase = "disconnecting"
    /\ phase' = "stopping"
    /\ Revoke
    /\ UNCHANGED <<backend, turn, stream>>

\* The serve task drains or its bounded wait expires. A surviving decoder can
\* still reach WaitForResult with its old context.
FinishStop ==
    /\ phase = "stopping"
    /\ phase' = IF turn = 1 THEN "reset" ELSE "closed"
    /\ UNCHANGED <<backend, turn, stream, handoff>>

TerminalStutter ==
    /\ phase \in {"closed", "idle"} /\ (phase = "closed" \/ turn = 2)
    /\ \A c \in Calls : http[c] \notin {"ingress", "assigned"}
    /\ UNCHANGED vars

Next ==
    \/ StartServer \/ ServerReady \/ ConnectBackend \/ SubmitPrompt \/ StartPump
    \/ ReadTool \/ Deliver \/ CompleteTurn \/ FailTurn \/ CancelStream
    \/ \E onEvent \in BOOLEAN : RejectAmbiguous(onEvent)
    \/ BeginReset \/ JoinPump \/ BeginStop \/ FinishStop \/ TerminalStutter
    \/ \E batch \in SUBSET Calls : EmitTool(batch)
    \/ \E c \in Calls : EnterHttp(c) \/ WaitForResult(c) \/ ReturnHttp(c) \/ CancelHttp(c)

NoCrossTurnResultLeak ==
    \A c \in Calls : outcome[c] \in Calls =>
        TurnOf(outcome[c]) = TurnOf(c) /\ http[c] /= "retired"

NoStuckHandlerAfterStopOrCancel ==
    \A c \in Calls : http[c] = "waiting" =>
        /\ active /\ phase \in {"submitting", "running"}
        /\ TurnOf(c) = turn /\ c \in Members(waiters)

MatchedToolDelivery ==
    /\ \A c \in Calls : outcome[c] \in Calls => outcome[c] = c
    /\ \A c \in TurnCalls(turn) : active /\ event[c] = "delivered" =>
           outcome[c] = c \/ c \in Members(early)

NoToolLeakAcrossReset ==
    phase \in {"reset", "closed"} =>
        ~active /\ waiters = <<>> /\ early = <<>> /\ queue = <<>> /\ step = {}
=============================================================================
