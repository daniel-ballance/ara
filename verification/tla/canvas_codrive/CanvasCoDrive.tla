----------------------------- MODULE CanvasCoDrive -----------------------------
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS Clients, MaxCalls
TokenIds == Clients
Arguments == {0, 1}
PinnedArgs == 2
Submissions == Arguments \cup {PinnedArgs}
NoToken == [rev |-> 0, gen |-> 0, args |-> 0, deadline |-> 0, trusted |-> FALSE]

VARIABLES now, revision, generation, trusted, live, closed, resolved, pending, spent,
          calls, loading, resultWriter, ownerAtWrite
vars == <<now, revision, generation, trusted, live, closed, resolved, pending, spent,
          calls, loading, resultWriter, ownerAtWrite>>

Running == {i \in 1..Len(calls) : calls[i].phase = "running"}
Committed == {i \in 1..Len(calls) : calls[i].phase = "committed"}
Latest == Len(calls)

Init ==
    /\ now = 0 /\ revision = 0 /\ generation = 1 /\ trusted = TRUE /\ live = TRUE /\ closed = FALSE
    /\ resolved = [c \in Clients |-> 0]
    /\ pending = [id \in TokenIds |-> NoToken]
    /\ spent = {}
    /\ calls = <<>>
    /\ loading = 0 /\ resultWriter = 0 /\ ownerAtWrite = 0

\* Resolve can suspend. The generation the lookup captured must be current
\* when the surface lock is acquired. The selected handle then stays leased.
Resolve(c) ==
    /\ live /\ ~closed /\ resolved[c] # generation
    /\ resolved' = [resolved EXCEPT ![c] = generation]
    /\ UNCHANGED <<now, revision, generation, trusted, live, closed, pending, spent,
                    calls, loading, resultWriter, ownerAtWrite>>

\* One representative opaque nonce per client. Actual challenges are bounded
\* by capacity and expiry. A rejected request can obtain the other nonce.
Issue(c, args) ==
    /\ live /\ ~closed /\ resolved[c] = generation
    /\ pending[c] = NoToken /\ c \notin spent /\ Len(calls) < MaxCalls
    /\ pending' = [pending EXCEPT ![c] =
                        [rev |-> revision, gen |-> generation, args |-> args, deadline |-> now + 1, trusted |-> trusted]]
    /\ UNCHANGED <<now, revision, generation, trusted, live, closed, resolved, spent,
                    calls, loading, resultWriter, ownerAtWrite>>

Admit(c, token, submitted) ==
    /\ ~closed /\ live /\ Len(calls) < MaxCalls /\ resolved[c] = generation
    /\ pending[token] # NoToken
    /\ LET challenge == pending[token] IN
       /\ now < challenge.deadline
       /\ challenge.rev = revision /\ challenge.gen = generation
       /\ (submitted = PinnedArgs \/ challenge.args = submitted)
       /\ challenge.trusted = trusted
       /\ calls' = Append(calls, [
                client |-> c, nonce |-> token, challenge |-> challenge,
                requestArgs |-> IF submitted = PinnedArgs THEN challenge.args ELSE submitted,
                liveAtAdmission |-> live,
                admissionRev |-> revision, admissionTime |-> now, admissionGen |-> generation,
                admissionTrust |-> trusted,
                pinnedGen |-> resolved[c], invokedGen |-> 0, executedArgs |-> challenge.args,
                phase |-> "running", committed |-> FALSE,
                published |-> FALSE, refreshed |-> FALSE])
    /\ pending' = [pending EXCEPT ![token] = NoToken]
    /\ spent' = spent \cup {token}
    /\ loading' = Len(calls) + 1
    /\ UNCHANGED <<now, revision, generation, trusted, live, closed, resolved, resultWriter, ownerAtWrite>>

Edit ==
    /\ ~closed /\ live /\ revision = 0
    /\ revision' = 1
    /\ UNCHANGED <<now, generation, trusted, live, closed, resolved, pending, spent,
                    calls, loading, resultWriter, ownerAtWrite>>

RevokeTrust ==
    /\ ~closed /\ trusted /\ trusted' = FALSE
    /\ UNCHANGED <<now, revision, generation, live, closed, resolved, pending, spent,
                    calls, loading, resultWriter, ownerAtWrite>>

Reload ==
    /\ ~closed /\ generation = 1
    /\ generation' = 2
    /\ UNCHANGED <<now, revision, trusted, live, closed, resolved, pending, spent,
                    calls, loading, resultWriter, ownerAtWrite>>

Tick ==
    /\ ~closed /\ now < 1 /\ now' = now + 1
    /\ UNCHANGED <<revision, generation, trusted, live, closed, resolved, pending, spent,
                    calls, loading, resultWriter, ownerAtWrite>>

Dismiss ==
    /\ ~closed /\ live /\ live' = FALSE /\ loading' = 0
    /\ UNCHANGED <<now, revision, generation, trusted, closed, resolved, pending, spent, calls, resultWriter, ownerAtWrite>>

\* A successful write is joined under the lock, including when cancellation
\* reaches the caller while the write is in progress. The state and commit
\* event are published before that cancellation can reach the outcome handler.
CommitResult(i) ==
    /\ i \in Running /\ live /\ i = Latest
    /\ calls' = [calls EXCEPT ![i].phase = "committed", ![i].committed = TRUE,
                               ![i].invokedGen = calls[i].pinnedGen]
    /\ resultWriter' = i /\ ownerAtWrite' = Latest /\ loading' = 0
    /\ UNCHANGED <<now, revision, generation, trusted, live, closed, resolved, pending, spent>>

FinishWithoutWrite(i) ==
    /\ i \in Running
    /\ (~live \/ i # Latest)
    /\ calls' = [calls EXCEPT ![i].phase = "completed",
                               ![i].published = TRUE, ![i].refreshed = live,
                               ![i].invokedGen = calls[i].pinnedGen]
    /\ UNCHANGED <<now, revision, generation, trusted, live, closed, resolved, pending, spent,
                    resultWriter, ownerAtWrite, loading>>

SettleCommitted(i, terminalPhase) ==
    /\ i \in Committed
    /\ calls' = [calls EXCEPT ![i].phase = terminalPhase,
                               ![i].published = TRUE, ![i].refreshed = live]
    /\ UNCHANGED <<now, revision, generation, trusted, live, closed, resolved, pending, spent,
                    resultWriter, ownerAtWrite, loading>>

FinishCommitted(i) == SettleCommitted(i, "completed")
CancelAfterCommit(i) == SettleCommitted(i, "completed")

CancelBeforeCommit(i) ==
    /\ i \in Running
    /\ calls' = [calls EXCEPT ![i].phase = "cancelled", ![i].invokedGen = calls[i].pinnedGen]
    /\ loading' = IF i = Latest THEN 0 ELSE loading
    /\ UNCHANGED <<now, revision, generation, trusted, live, closed, resolved, pending, spent,
                    resultWriter, ownerAtWrite>>

Close ==
    /\ ~closed /\ Running = {} /\ Committed = {}
    /\ closed' = TRUE
    /\ UNCHANGED <<now, revision, generation, trusted, live, resolved, pending, spent,
                    calls, loading, resultWriter, ownerAtWrite>>

Terminal == closed /\ UNCHANGED vars

Next ==
    IF Committed # {}
    THEN \E i \in Committed : FinishCommitted(i) \/ CancelAfterCommit(i)
    ELSE \/ \E c \in Clients : Resolve(c) \/ \E args \in Arguments : Issue(c, args)
         \/ \E c \in Clients, t \in TokenIds, args \in Submissions : Admit(c, t, args)
         \/ Edit \/ RevokeTrust \/ Reload \/ Tick \/ Dismiss
         \/ \E i \in Running : CommitResult(i) \/ FinishWithoutWrite(i) \/ CancelBeforeCommit(i)
         \/ Close \/ Terminal

SingleUse ==
    Cardinality({calls[i].nonce : i \in 1..Len(calls)}) = Len(calls)

ScopedApproval ==
    \A i \in 1..Len(calls) :
        LET call == calls[i] IN
        /\ call.challenge.rev = call.admissionRev
        /\ call.challenge.gen = call.admissionGen
        /\ call.challenge.trusted = call.admissionTrust
        /\ call.admissionTime < call.challenge.deadline
        /\ call.requestArgs = call.challenge.args
        /\ call.executedArgs = call.challenge.args

PinnedLiveAdmission ==
    \A i \in 1..Len(calls) :
        /\ calls[i].liveAtAdmission /\ calls[i].pinnedGen = calls[i].admissionGen
        /\ calls[i].phase # "running" => calls[i].invokedGen = calls[i].pinnedGen

NoCancelledEffects ==
    \A i \in 1..Len(calls) :
        calls[i].phase = "cancelled" =>
        ~calls[i].committed /\ ~calls[i].published /\ ~calls[i].refreshed /\ resultWriter # i

CommittedOutcomePublishesCompletion ==
    \A i \in 1..Len(calls) :
        calls[i].committed =>
        (calls[i].phase = "committed" \/ (calls[i].phase = "completed" /\ calls[i].published))

NoStaleOutcome == resultWriter = ownerAtWrite

LoadingOwnedByLatest ==
    loading = IF live /\ Latest \in Running THEN Latest ELSE 0
=============================================================================
