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
// Source locations under ara-core/src/ara/core/:
const sourceLines = {
  BeginStart: "runtime/reload.py:213",
  FinishStart: "runtime/reload.py:118",
  CancelStart: "runtime/reload.py:152",
  CommitStart: "runtime/reload.py:233",
  CleanupStartLoser: "runtime/reload.py:98",
  AcquireTurn: "runtime/turn.py:254",
  ReleaseTurn: "runtime/turn.py:525",
  PrepareReload: "runtime/reload.py:252",
  BeginReloadStart: "runtime/reload.py:118",
  FinishReloadStart: "runtime/reload.py:149",
  CancelReloadStart: "runtime/reload.py:152",
  CommitReload: "runtime/reload.py:294",
  CleanupReloadLoser: "runtime/reload.py:98",
  RunRetire: "runtime/reload.py:190",
  BeginClose: "session.py:474",
  FinishClose: "runtime/reload.py:408",
  IssueOrUpdateSurface: "runtime/canvas_service.py:172",
  RemoveSurface: "runtime/canvas_service.py:292",
  ForkSurface: "runtime/session_ops.py:408",
  ReconcileSurface: "runtime/canvas_service.py:310",
  DispatchAction: "runtime/surface_actions.py:27",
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
