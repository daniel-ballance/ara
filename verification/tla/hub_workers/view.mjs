export const title = "Project worker startup, idle drain, stop, and shutdown";

const running = new Set(["alive", "termSent", "killSent"]);
const startingPhases = new Set(["spawn", "probe", "sleep", "stderr"]);

export function state({ caller, proc, registered, stop, restarted, close, leases = [], childBusy, reapPhase, passiveSub }) {
  const live = Object.keys(proc).filter((worker) => running.has(proc[worker]));
  const ready = live.includes(String(registered));
  const signalled = live.find((worker) => proc[worker] !== "alive");
  const phases = Object.values(caller);
  const context = [];

  if (live.length > 1) context.push("Two live workers");
  else if (ready) context.push("Worker ready");
  else if (signalled) context.push(proc[signalled] === "killSent" ? "Awaiting exit after SIGKILL" : "Awaiting exit after SIGTERM");
  else if (live.length) context.push("Unregistered worker alive");
  else context.push("No live worker");

  if (phases.some((phase) => startingPhases.has(phase))) context.push("startup in progress");
  if (phases.includes("drain")) context.push("cancelled startup draining process creation");
  if (phases.includes("lock")) context.push("ensure waiting for project lock");
  if (stop === "lock") context.push("stop waiting for project lock");
  if (stop === "reap") context.push("stop holds project lock through reap");
  if (stop === "done" && !restarted) context.push("stop returned");
  if (close === "lock") context.push("shutdown waiting for project lock");
  else if (close === "done") context.push("hub closed");
  else if (close !== "idle") context.push("hub closing");
  if (leases.length) context.push(`${leases.length} active lease(s)`);
  if (childBusy) context.push("child busy");
  if (reapPhase === "admission") context.push("waiting for child drain decision");
  if (reapPhase === "reap") context.push("waiting for idle worker to exit");
  if (passiveSub === "waiting") context.push("passive subscriber waiting for wake");
  if (live.some((worker) => caller[worker] === "cancelled")) context.push("cancelled startup left a child");
  return context.join(" · ");
}

const steps = {
  StartEnsure: "request a worker",
  AcquireEnsure: "resume the waiting worker request",
  CancelLockWait: "cancel the request waiting for the project lock",
  CompleteCreate: "finish creating the child process",
  ObserveExit: "observe the child process exit",
  CancelShieldedCreate: "cancel startup and drain process creation",
  ResumeFailedCreate: "finish startup after process creation fails",
  PollHealth: "check worker health",
  HealthMiss: "wait before checking health again",
  HealthReady: "publish the healthy worker",
  CancelPolling: "cancel startup during health polling and schedule reaping",
  FailPolling: "schedule reaping after startup fails",
  StartStop: "start stopping the project worker",
  StartClose: "close worker admission and request startup cancellation",
  DispatchClose: "snapshot the project locks for shutdown",
  StartCloseSweep: "acquire or queue for the project lock during shutdown",
  AcquireStop: "resume the waiting stop or shutdown sweep under the lock",
  StartReaper: "start reaping the child",
  EscalateReap: "send SIGKILL after the SIGTERM grace period",
  FinishReap: "the reaper finishes after observing exit",
  InterruptCleanup: "defer another cancellation while cleanup finishes",
  JoinReaper: "resume after reaping and release the project lock",
  FinishClose: "finish closing the HTTP client and return from shutdown",
  AdmitLease: "acquire a lease for an active request",
  ReleaseLease: "release the lease after the response ends",
  ChangeChildBusy: "start or finish detached child work",
  StartReap: "check an idle worker or queue for its project lock",
  AcquireReap: "recheck idle drain eligibility under the lock",
  DrainAccept: "accept drain in the idle child and begin reaping",
  DrainRefuse: "return from a busy or unavailable child's drain attempt",
  FinishIdleReap: "observe the idle worker's exit and release the lock",
  CancelDrainOnClose: "cancel the pending idle admission before shutdown",
  StartPassiveSub: "subscribe to the sleeping worker's journal",
  WakePassiveSub: "notify the passive subscriber and close its stream",
  TerminalStutter: "shutdown remains complete",
};

export function step(action, from, to) {
  if (action === "StartStop" && to.stop === "done") return "stop returns";
  if (action === "StartEnsure" && from.stop === "reap") return "request a replacement while stop waits for exit";
  if (action === "CompleteCreate" && Object.entries(to.proc).some(
    ([worker, phase]) => phase === "createFailed" && from.proc[worker] !== phase,
  )) {
    return "the operating system rejects process creation";
  }
  if (action === "HealthReady" && from.close !== "idle") return "schedule reaping after health returns during shutdown";
  return steps[action];
}
