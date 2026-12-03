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

  return parts.join(" · ");
}

// Reference map (not exported: /statechart only allows state, step, group, colors, title).
// Line ranges in ara-core/src/ara/core/session.py and ara-core/src/ara/core/plugins.py:
const sourceLines = {
  BeginStart: [[1441, 1456], [1345, 1365]],
  FinishStart: [[1365, 1375]],
  CancelStart: [[1376, 1384]],
  CommitStart: [[1459, 1471]],
  CleanupStartLoser: [[1472, 1473], [1327, 1343]],
  AcquireTurn: [[614, 615]],
  ReleaseTurn: [[617, 620]],
  PrepareReload: [[1491, 1515], [997, 1051]],
  BeginReloadStart: [[1345, 1365]],
  FinishReloadStart: [[1365, 1375]],
  CancelReloadStart: [[1376, 1384]],
  CommitReload: [[1523, 1555]],
  CleanupReloadLoser: [[1557, 1558], [1327, 1343]],
  RunRetire: [[1420, 1428]],
  BeginClose: [[3290, 3319]],
  FinishClose: [[3325, 3344]],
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
