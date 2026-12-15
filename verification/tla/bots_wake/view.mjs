export const title = "Bot auto-wake peers, routines, and Slack interactivity";

export function state({ closed, unread, waking, wakePhase, rewakePending, routineActive, slackRunning }) {
  const parts = [closed ? "Bus closed" : "Bus open"];
  if (waking) {
    parts.push(wakePhase === "drained" ? "Bot turn finishing after inbox take" : "Bot turn running");
  } else {
    parts.push("Bot idle");
  }
  if (unread > 0) parts.push(`${unread} unread peer message(s)`);
  if (rewakePending) parts.push("Re-wake queued");
  if (routineActive > 0) parts.push(`Routine active (${routineActive})`);
  if (slackRunning > 0) parts.push(`Slack thread locked (${slackRunning})`);
  return parts.join(" · ");
}

const steps = {
  PeerSend: "deliver a peer message and schedule or queue an auto-wake",
  TakeInbox: "take pending peer messages into the active bot turn",
  WakeComplete: "finish the wake turn and re-wake if new unread messages arrived",
  RoutineTickStart: "start a due routine from the scheduler tick",
  RoutineRunNowStart: "start a manual run_now execution under the in-flight guard",
  RoutineFinish: "complete the active routine and release its in-flight guard",
  SlackInteractiveStart: "authorize, deduplicate, lock thread, and run a Slack interactive action",
  SlackTurnFinish: "finish the serialized Slack thread turn and release its lock",
  Close: "close the hub peer bus and clear pending re-wakes",
  TerminalStutter: "the bounded run remains cleanly stopped",
};

export function step(action) {
  return steps[action] || action;
}
