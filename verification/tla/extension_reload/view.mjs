export const title = "Extension generation refcounting, hot-reload, and shutdown";

export function state({
  currentGen,
  extState,
  turnPhase,
  turnGen,
  startPhase,
  reloadPhase,
  closePhase,
  closed,
  surfaceExt,
  surfaceStale,
}) {
  const running = Object.keys(extState).filter((e) => extState[e] === "running");
  const starting = Object.keys(extState).filter((e) => extState[e] === "starting");
  const reloads = Object.values(reloadPhase);
  const parts = [];

  parts.push(`Gen ${currentGen}`);
  if (running.length) parts.push(`running: ${running.join(",")}`);
  if (starting.length) parts.push(`starting: ${starting.join(",")}`);
  if (!running.length && !starting.length) parts.push("no live lifespans");

  if (turnPhase === "active") parts.push(`turn holds gen ${turnGen}`);
  if (startPhase === "starting" || startPhase === "committing") parts.push("initial start in flight");
  if (reloads.some((p) => p === "prepared" || p === "starting" || p === "committing" || p === "cleanup")) {
    parts.push("reload in flight");
  }
  if (closePhase === "done") parts.push("runtime closed");
  else if (closed) parts.push("closing runtime");

  if (surfaceStale) parts.push("stale Canvas tile");
  else if (surfaceExt && surfaceExt !== "none") parts.push("Canvas tile: " + surfaceExt);

  return parts.join(" · ");
}

// Reference map (not exported: /statechart only allows state, step, group, colors, title).
// Source functions in ara-core/src/ara/core/session.py:
const sourceLines = {
  BeginStart: 2291,
  FinishStart: 1582,
  CancelStart: 1582,
  CommitStart: 2291,
  CleanupStartLoser: 1562,
  AcquireTurn: 4141,
  ReleaseTurn: 4141,
  PrepareReload: 2329,
  BeginReloadStart: 1582,
  FinishReloadStart: 1582,
  CancelReloadStart: 1582,
  CommitReload: 2329,
  CleanupReloadLoser: 1562,
  RunRetire: 1653,
  BeginClose: 4583,
  FinishClose: 4583,
  IssueOrUpdateSurface: 1759,
  RemoveSurface: 1884,
  ForkSurface: 2885,
  ReconcileSurface: 1907,
  DispatchAction: 3753,
};

const steps = {
  BeginStart: "begin initial extension startup",
  FinishStart: "finish starting the initial lifespan",
  CancelStart: "cancel initial startup and stop its lifespan",
  CommitStart: "commit initial startup or schedule loser cleanup",
  CleanupStartLoser: "stop unreferenced lifespans from superseded initial startup",
  AcquireTurn: "acquire a generation lease for an active turn",
  ReleaseTurn: "release the active turn lease",
  PrepareReload: "prepare a reload candidate generation under the reload lock",
  BeginReloadStart: "bind new hosts and begin starting unstarted lifespans outside the lock",
  FinishReloadStart: "finish starting the reload candidate lifespan",
  CancelReloadStart: "cancel reload startup and stop its fresh lifespan",
  CommitReload: "commit the reload generation or schedule loser cleanup",
  CleanupReloadLoser: "stop unreferenced lifespans from a superseded reload",
  RunRetire: "drain a retired generation and stop only unreferenced lifespans",
  IssueOrUpdateSurface: "issue or update a tile through the current extension",
  RemoveSurface: "remove a tile through the current extension",
  ForkSurface: "copy the tile without its action binding",
  ReconcileSurface: "reconcile the tile against the live generation",
  DispatchAction: "check whether the tile can dispatch its action",
  BeginClose: "close admission and cancel active turns and retire tasks",
  FinishClose: "sweep all remaining lifespans after in-flight tasks drain",
  TerminalStutter: "runtime shutdown remains complete",
};

export function step(action, from, to) {
  if (action === "CommitReload" && to.reloadPhase !== from.reloadPhase) {
    const loser = Object.values(to.reloadPhase).includes("cleanup");
    if (loser) return "supersede an older reload and schedule unshared cleanup";
  }
  return steps[action] ?? action;
}
