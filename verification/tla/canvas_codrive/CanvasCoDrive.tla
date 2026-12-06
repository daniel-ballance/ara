----------------------------- MODULE CanvasCoDrive -----------------------------
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS Clients, MaxCalls
TokenIds == Clients
Arguments == {0, 1}
NoToken == [rev |-> 0, gen |-> 0, args |-> 0, deadline |-> 0, trusted |-> FALSE]

VARIABLES now, revision, generation, trusted, live, closed, resolved, pending, spent,
          calls, loading, resultWriter, ownerAtWrite
vars == <<now, revision, generation, trusted, live, closed, resolved, pending, spent,
          calls, loading, resultWriter, ownerAtWrite>>

Running == {i \in 1..Len(calls) : calls[i].phase = "running"}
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
       /\ challenge.rev = revision /\ challenge.gen = generation /\ challenge.args = submitted
       /\ challenge.trusted = trusted
       /\ calls' = Append(calls, [
                client |-> c, nonce |-> token, challenge |-> challenge,
                requestArgs |-> submitted, liveAtAdmission |-> live,
                admissionRev |-> revision, admissionTime |-> now, admissionGen |-> generation,
                admissionTrust |-> trusted,
                pinnedGen |-> resolved[c], invokedGen |-> 0, executedArgs |-> challenge.args,
                phase |-> "running", published |-> FALSE, refreshed |-> FALSE])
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

\* Admission/lease is before the await. Even if a reload happens during the
\* call, completion belongs to the original pinned handle.
Finish(i) ==
    /\ i \in Running
    /\ calls' = [calls EXCEPT ![i].phase = "completed",
                               ![i].published = TRUE, ![i].refreshed = live,
                               ![i].invokedGen = calls[i].pinnedGen]
    /\ IF live /\ i = Latest
       THEN /\ resultWriter' = i /\ ownerAtWrite' = Latest /\ loading' = 0
       ELSE UNCHANGED <<resultWriter, ownerAtWrite, loading>>
    /\ UNCHANGED <<now, revision, generation, trusted, live, closed, resolved, pending, spent>>

Cancel(i) ==
    /\ i \in Running
    /\ calls' = [calls EXCEPT ![i].phase = "cancelled", ![i].invokedGen = calls[i].pinnedGen]
    /\ loading' = IF i = Latest THEN 0 ELSE loading
    /\ UNCHANGED <<now, revision, generation, trusted, live, closed, resolved, pending, spent,
                    resultWriter, ownerAtWrite>>

Close ==
    /\ ~closed /\ Running = {}
    /\ closed' = TRUE
    /\ UNCHANGED <<now, revision, generation, trusted, live, resolved, pending, spent,
                    calls, loading, resultWriter, ownerAtWrite>>

Terminal == closed /\ UNCHANGED vars

Next ==
    \/ \E c \in Clients : Resolve(c) \/ \E args \in Arguments : Issue(c, args)
    \/ \E c \in Clients, t \in TokenIds, args \in Arguments : Admit(c, t, args)
    \/ Edit \/ RevokeTrust \/ Reload \/ Tick \/ Dismiss
    \/ \E i \in Running : Finish(i) \/ Cancel(i)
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
        ~calls[i].published /\ ~calls[i].refreshed /\ resultWriter # i

NoStaleOutcome == resultWriter = ownerAtWrite

LoadingOwnedByLatest ==
    loading = IF live /\ Latest \in Running THEN Latest ELSE 0
=============================================================================
