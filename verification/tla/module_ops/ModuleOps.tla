----------------------------- MODULE ModuleOps -----------------------------
EXTENDS Naturals, FiniteSets

CONSTANTS
    Views,          \* e.g. {v1, v2} (Monitor 1 and Monitor 2 sharing a module scope)
    Selections      \* e.g. {s1, s2} (distinct explicit device-ID selections)

UpstreamRevs == {1, 2}
MaxPageRev == 2
MaxExecs == 2

VARIABLES
    open,           \* Runtime open flag
    autonomyCeiling,\* "observe" | "assist": downward-only host/manifest ceiling
    autonomyMode,   \* "observe" | "assist"
    agentState,     \* "idle" | "pending" | "done": bounded agent MCP write approval cycle
    pageSel,        \* [Views -> Selections]: human-owned /selection per view
    pageRev,        \* [Views -> 0..MaxPageRev]: monotonic per-view PageState rev
    agentTainted,   \* [Views -> BOOLEAN]: whether model wrote /agent/* in view
    upstreamRev,    \* 1..2: live upstream Kestra flow revision / NetBox pre-state
    challenges,     \* [Views -> {none} \cup challenge record]: pending preview/confirm token per view
    execCount,      \* Number of executed mutations (bounded by MaxExecs)
    executed,       \* Set of executed mutation records
    tileMounted,    \* Whether the subscribed module tile is mounted
    subRefCount,    \* 0..1: refcount of active subscribe_on registrations
    pageVisible,    \* Whether an operator viewport currently shows the tile's page
    pageDirty,      \* Whether an event arrived while page was unseen
    refreshRunning, \* At most 1 refresh running
    refreshPending, \* At most 1 pending coalesced refresh
    autoCascade     \* Ghost flag: TRUE iff any reactive on_change/subscribe_on wrote state or mutated

vars == <<
    open, autonomyCeiling, autonomyMode, agentState, pageSel, pageRev, agentTainted, upstreamRev,
    challenges, execCount, executed, tileMounted, subRefCount,
    pageVisible, pageDirty, refreshRunning, refreshPending, autoCascade
>>

None == [kind |-> "none"]

TypeOK ==
    /\ open \in BOOLEAN
    /\ autonomyCeiling \in {"observe", "assist"}
    /\ autonomyMode \in {"observe", "assist"}
    /\ agentState \in {"idle", "pending", "done"}
    /\ pageSel \in [Views -> Selections]
    /\ pageRev \in [Views -> 0..MaxPageRev]
    /\ agentTainted \in [Views -> BOOLEAN]
    /\ upstreamRev \in UpstreamRevs
    /\ execCount \in 0..MaxExecs
    /\ tileMounted \in BOOLEAN
    /\ subRefCount \in 0..1
    /\ pageVisible \in BOOLEAN
    /\ pageDirty \in BOOLEAN
    /\ refreshRunning \in BOOLEAN
    /\ refreshPending \in BOOLEAN
    /\ autoCascade \in BOOLEAN

Init ==
    /\ open = TRUE
    /\ autonomyCeiling = "assist"
    /\ autonomyMode = "assist"
    /\ agentState = "idle"
    /\ pageSel = [v \in Views |-> CHOOSE s \in Selections : TRUE]
    /\ pageRev = [v \in Views |-> 0]
    /\ agentTainted = [v \in Views |-> FALSE]
    /\ upstreamRev = 1
    /\ challenges = [v \in Views |-> None]
    /\ execCount = 0
    /\ executed = {}
    /\ tileMounted = TRUE
    /\ subRefCount = 1
    /\ pageVisible = FALSE
    /\ pageDirty = FALSE
    /\ refreshRunning = FALSE
    /\ refreshPending = FALSE
    /\ autoCascade = FALSE

\* --- PageState & Autonomy transitions ---

\* User updates /selection in exactly one view v; never affects other views (ScopeIsolation).
UserSelect(v, s) ==
    /\ open
    /\ pageRev[v] < MaxPageRev
    /\ pageSel[v] # s
    /\ pageSel' = [pageSel EXCEPT ![v] = s]
    /\ pageRev' = [pageRev EXCEPT ![v] = @ + 1]
    /\ UNCHANGED <<open, autonomyCeiling, autonomyMode, agentState, agentTainted, upstreamRev, challenges,
                   execCount, executed, tileMounted, subRefCount, pageVisible,
                   pageDirty, refreshRunning, refreshPending, autoCascade>>

\* Model may ONLY write to /agent/* (tainting that view), never /selection or pageRev of human fields.
ModelWriteAgent(v) ==
    /\ open
    /\ ~agentTainted[v]
    /\ agentTainted' = [agentTainted EXCEPT ![v] = TRUE]
    /\ UNCHANGED <<open, autonomyCeiling, autonomyMode, agentState, pageSel, pageRev, upstreamRev, challenges,
                   execCount, executed, tileMounted, subRefCount, pageVisible,
                   pageDirty, refreshRunning, refreshPending, autoCascade>>

\* Operator toggles runtime autonomy mode between observe and assist, bounded by host ceiling.
SetAutonomy(m) ==
    /\ open
    /\ autonomyMode # m
    /\ (m = "observe" \/ autonomyCeiling = "assist")
    /\ autonomyMode' = m
    /\ UNCHANGED <<open, autonomyCeiling, agentState, pageSel, pageRev, agentTainted, upstreamRev, challenges,
                   execCount, executed, tileMounted, subRefCount, pageVisible,
                   pageDirty, refreshRunning, refreshPending, autoCascade>>

\* Host config or app manifest lowers the autonomy ceiling to observe, immediately clamping live mode.
LowerCeiling ==
    /\ open
    /\ autonomyCeiling = "assist"
    /\ autonomyCeiling' = "observe"
    /\ autonomyMode' = "observe"
    /\ UNCHANGED <<open, agentState, pageSel, pageRev, agentTainted, upstreamRev, challenges,
                   execCount, executed, tileMounted, subRefCount, pageVisible,
                   pageDirty, refreshRunning, refreshPending, autoCascade>>

\* Agent inside CodeMode invokes a mutating MCP tool: blocked in observe, otherwise suspends on operator approval.
AgentRequestWrite ==
    /\ open
    /\ autonomyMode = "assist"
    /\ agentState = "idle"
    /\ execCount < MaxExecs
    /\ agentState' = "pending"
    /\ UNCHANGED <<open, autonomyCeiling, autonomyMode, pageSel, pageRev, agentTainted, upstreamRev, challenges,
                   execCount, executed, tileMounted, subRefCount, pageVisible,
                   pageDirty, refreshRunning, refreshPending, autoCascade>>

\* Operator approves pending agent MCP write and PersistentMCPToolset re-admits while still in assist mode.
AgentApproveSuccess ==
    /\ open
    /\ agentState = "pending"
    /\ autonomyMode = "assist"
    /\ execCount < MaxExecs
    /\ agentState' = "done"
    /\ execCount' = execCount + 1
    /\ executed' = executed \cup {[
           actor |-> "agent",
           selMatch |-> TRUE,
           upstreamMatch |-> TRUE,
           mode |-> autonomyMode,
           confirmed |-> TRUE,
           tainted |-> FALSE,
           fromAuto |-> FALSE
       ]}
    /\ UNCHANGED <<open, autonomyCeiling, autonomyMode, pageSel, pageRev, agentTainted, upstreamRev, challenges,
                   tileMounted, subRefCount, pageVisible, pageDirty,
                   refreshRunning, refreshPending, autoCascade>>

\* Operator denies pending agent MCP write OR autonomy downgraded to observe before re-admission (zero mutation).
AgentApproveRejected ==
    /\ open
    /\ agentState = "pending"
    /\ agentState' = "done"
    /\ UNCHANGED <<open, autonomyCeiling, autonomyMode, pageSel, pageRev, agentTainted, upstreamRev, challenges,
                   execCount, executed, tileMounted, subRefCount, pageVisible,
                   pageDirty, refreshRunning, refreshPending, autoCascade>>

\* Upstream NetBox device state or Kestra flow revision drifts (1 -> 2).
UpstreamDrift ==
    /\ open
    /\ upstreamRev = 1
    /\ upstreamRev' = 2
    /\ UNCHANGED <<open, autonomyCeiling, autonomyMode, agentState, pageSel, pageRev, agentTainted, challenges,
                   execCount, executed, tileMounted, subRefCount, pageVisible,
                   pageDirty, refreshRunning, refreshPending, autoCascade>>

\* --- Preview-first confirmation & guarded execution ---

\* Operator clicks guarded action in view v: blocked in observe mode; otherwise runs read-only
\* preview tool and pins (sel, pageRev, upstreamRev, tainted) into a single-use challenge.
PreviewAction(v, readsTainted) ==
    /\ open
    /\ tileMounted
    /\ autonomyMode = "assist"
    /\ challenges[v] = None
    /\ (~readsTainted \/ agentTainted[v])
    /\ challenges' = [challenges EXCEPT ![v] = [
           kind |-> "pending",
           sel |-> pageSel[v],
           rev |-> pageRev[v],
           digestSel |-> pageSel[v],
           digestUpstream |-> upstreamRev,
           tainted |-> readsTainted,
           used |-> FALSE
       ]]
    /\ UNCHANGED <<open, autonomyCeiling, autonomyMode, agentState, pageSel, pageRev, agentTainted, upstreamRev,
                   execCount, executed, tileMounted, subRefCount, pageVisible,
                   pageDirty, refreshRunning, refreshPending, autoCascade>>

\* Operator redeems pending challenge in view v.
\* Fails closed if autonomy downgraded to observe, selection changed (pageRev mismatch),
\* upstream drifted (upstreamRev mismatch), or token already used.
RedeemSuccess(v) ==
    /\ open
    /\ tileMounted
    /\ autonomyMode = "assist"
    /\ execCount < MaxExecs
    /\ challenges[v].kind = "pending"
    /\ ~challenges[v].used
    /\ challenges[v].rev = pageRev[v]
    /\ challenges[v].digestUpstream = upstreamRev
    /\ challenges' = [challenges EXCEPT ![v] = None]
    /\ execCount' = execCount + 1
    /\ executed' = executed \cup {[
           actor |-> "user",
           selMatch |-> (challenges[v].sel = challenges[v].digestSel /\ challenges[v].sel = pageSel[v]),
           upstreamMatch |-> (challenges[v].digestUpstream = upstreamRev),
           mode |-> autonomyMode,
           confirmed |-> TRUE,
           tainted |-> challenges[v].tainted,
           fromAuto |-> FALSE
       ]}
    /\ UNCHANGED <<open, autonomyCeiling, autonomyMode, agentState, pageSel, pageRev, agentTainted, upstreamRev,
                   tileMounted, subRefCount, pageVisible, pageDirty,
                   refreshRunning, refreshPending, autoCascade>>

\* Redemption rejected due to observe downgrade, changed selection, or upstream drift:
\* consumes/invalidates challenge with zero mutation.
RedeemRejected(v) ==
    /\ open
    /\ challenges[v].kind = "pending"
    /\ (autonomyMode = "observe" \/ challenges[v].rev # pageRev[v] \/ challenges[v].digestUpstream # upstreamRev)
    /\ challenges' = [challenges EXCEPT ![v] = None]
    /\ UNCHANGED <<open, autonomyCeiling, autonomyMode, agentState, pageSel, pageRev, agentTainted, upstreamRev,
                   execCount, executed, tileMounted, subRefCount, pageVisible,
                   pageDirty, refreshRunning, refreshPending, autoCascade>>

\* --- Visibility-gated subscription & reactive lifecycle ---

\* NetBox changelog / push event arrives while tile is mounted.
EventArrives ==
    /\ open
    /\ tileMounted
    /\ IF pageVisible
       THEN /\ IF refreshRunning
               THEN /\ refreshPending' = TRUE
                    /\ UNCHANGED <<refreshRunning, pageDirty>>
               ELSE /\ refreshRunning' = TRUE
                    /\ UNCHANGED <<refreshPending, pageDirty>>
       ELSE /\ pageDirty' = TRUE
            /\ UNCHANGED <<refreshRunning, refreshPending>>
    /\ UNCHANGED <<open, autonomyCeiling, autonomyMode, agentState, pageSel, pageRev, agentTainted, upstreamRev,
                   challenges, execCount, executed, tileMounted, subRefCount,
                   pageVisible, autoCascade>>

\* Operator focuses the page: flushes dirty flag into a single bounded refresh if mounted.
FocusPage ==
    /\ open
    /\ ~pageVisible
    /\ pageVisible' = TRUE
    /\ IF tileMounted /\ pageDirty
       THEN /\ pageDirty' = FALSE
            /\ IF refreshRunning
               THEN /\ refreshPending' = TRUE
                    /\ UNCHANGED refreshRunning
               ELSE /\ refreshRunning' = TRUE
                    /\ UNCHANGED refreshPending
       ELSE UNCHANGED <<pageDirty, refreshRunning, refreshPending>>
    /\ UNCHANGED <<open, autonomyCeiling, autonomyMode, agentState, pageSel, pageRev, agentTainted, upstreamRev,
                   challenges, execCount, executed, tileMounted, subRefCount, autoCascade>>

\* Operator blurs / leaves the page (cancels in-flight refresh cleanly if none visible).
BlurPage ==
    /\ open
    /\ pageVisible
    /\ ~refreshRunning
    /\ pageVisible' = FALSE
    /\ UNCHANGED <<open, autonomyCeiling, autonomyMode, agentState, pageSel, pageRev, agentTainted, upstreamRev,
                   challenges, execCount, executed, tileMounted, subRefCount,
                   pageDirty, refreshRunning, refreshPending, autoCascade>>

\* Running read-only refresh finishes; promotes at most 1 pending coalesced refresh if still visible.
FinishRefresh ==
    /\ open
    /\ refreshRunning
    /\ IF refreshPending /\ tileMounted /\ pageVisible
       THEN /\ refreshPending' = FALSE
            /\ refreshRunning' = TRUE
       ELSE /\ refreshRunning' = FALSE
            /\ refreshPending' = FALSE
    /\ UNCHANGED <<open, autonomyCeiling, autonomyMode, agentState, pageSel, pageRev, agentTainted, upstreamRev,
                   challenges, execCount, executed, tileMounted, subRefCount,
                   pageVisible, pageDirty, autoCascade>>

\* Unmount / dismiss the module tile: drops refcount to 0 and clears dirty/refresh/pending challenges.
UnmountTile ==
    /\ open
    /\ tileMounted
    /\ tileMounted' = FALSE
    /\ subRefCount' = 0
    /\ pageDirty' = FALSE
    /\ refreshRunning' = FALSE
    /\ refreshPending' = FALSE
    /\ challenges' = [v \in Views |-> None]
    /\ UNCHANGED <<open, autonomyCeiling, autonomyMode, agentState, pageSel, pageRev, agentTainted, upstreamRev,
                   execCount, executed, pageVisible, autoCascade>>

\* Close runtime cleanly once quiescent.
Close ==
    /\ open
    /\ ~refreshRunning
    /\ ~refreshPending
    /\ open' = FALSE
    /\ tileMounted' = FALSE
    /\ subRefCount' = 0
    /\ pageDirty' = FALSE
    /\ agentState' = "done"
    /\ challenges' = [v \in Views |-> None]
    /\ UNCHANGED <<autonomyCeiling, autonomyMode, pageSel, pageRev, agentTainted, upstreamRev,
                   execCount, executed, pageVisible, refreshRunning, refreshPending, autoCascade>>

TerminalStutter ==
    /\ ~open
    /\ UNCHANGED vars

Next ==
    \/ \E v \in Views, s \in Selections : UserSelect(v, s)
    \/ \E v \in Views : ModelWriteAgent(v)
    \/ \E m \in {"observe", "assist"} : SetAutonomy(m)
    \/ LowerCeiling
    \/ AgentRequestWrite
    \/ AgentApproveSuccess
    \/ AgentApproveRejected
    \/ UpstreamDrift
    \/ \E v \in Views, t \in BOOLEAN : PreviewAction(v, t)
    \/ \E v \in Views : RedeemSuccess(v)
    \/ \E v \in Views : RedeemRejected(v)
    \/ EventArrives
    \/ FocusPage
    \/ BlurPage
    \/ FinishRefresh
    \/ UnmountTile
    \/ Close
    \/ TerminalStutter

Spec == Init /\ [][Next]_vars

\* --- Safety Invariants ---

ScopeIsolation ==
    \A v \in Views :
        challenges[v].kind = "pending" => challenges[v].rev <= pageRev[v]

PreviewBoundExecution ==
    \A e \in executed :
        /\ e.confirmed = TRUE
        /\ e.selMatch = TRUE
        /\ e.upstreamMatch = TRUE

NoTaintedSilentWrite ==
    \A e \in executed : e.tainted => e.confirmed = TRUE

NoAutomaticCascade ==
    /\ ~autoCascade
    /\ \A e \in executed : ~e.fromAuto

SubscriptionLifecycle ==
    /\ ((~tileMounted \/ ~open) => (subRefCount = 0 /\ ~pageDirty /\ ~refreshRunning /\ ~refreshPending))
    /\ ((~pageVisible) => ~refreshRunning)
    /\ (tileMounted /\ open => subRefCount = 1)

ObserveNeverMutates ==
    /\ (autonomyCeiling = "observe" => autonomyMode = "observe")
    /\ \A e \in executed : e.mode # "observe"

=============================================================================
