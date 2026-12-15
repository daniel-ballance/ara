export const title = "Claude and Antigravity tool handoff";

const phases = {
  new: "Bridge has not started",
  starting: "Waiting for the localhost server",
  connecting: "Connecting the provider",
  idle: "Ready for a prompt",
  submitting: "Submitting the prompt",
  running: "Provider prompt running",
  dirty: "Prompt ended and the provider must reconnect",
  joining: "Joining the cancelled provider task",
  disconnecting: "Disconnecting the provider",
  stopping: "Waiting for the localhost server to stop",
  reset: "Reset completed",
  closed: "Bridge closed",
};

const seqValues = (seq) => (Array.isArray(seq) ? seq : Object.values(seq || {}));

export function state({ backend, turn, phase, active, http, early, waiters }) {
  const waitingCalls = seqValues(waiters);
  const earlyCalls = seqValues(early);
  const parts = [
    backend === "claude" ? "Claude" : "Antigravity",
    turn ? `Prompt ${turn}` : "Before the first prompt",
    phases[phase],
  ];
  if (active) parts.push("Accepting tool requests for this prompt");
  if (Object.values(http).includes("ingress")) parts.push("HTTP request decoding");
  if (Object.values(http).includes("assigned")) parts.push("Resolved handler waiting to resume");
  if (waitingCalls.length) parts.push(`Waiting HTTP calls ${waitingCalls.join(", ")}`);
  if (earlyCalls.length) parts.push(`Buffered tool returns ${earlyCalls.join(", ")}`);
  return parts.join(" · ");
}

// Reference map (not exported: /statechart only allows state, step, group, colors, title).
// Line ranges by file under ara-core/src/ara/providers:
const sourceLines = {
  StartServer: { "_mcp_bridge.py": [[205, 248]] },
  ServerReady: {
    "_mcp_bridge.py": [[244, 248]],
    "claude/session.py": [[215, 260]],
    "google_ai/session.py": [[236, 290]],
  },
  ConnectBackend: { "claude/session.py": [[255, 301]], "google_ai/session.py": [[285, 348]] },
  SubmitPrompt: {
    "_mcp_bridge.py": [[276, 278]], "claude/session.py": [[302, 358]], "google_ai/session.py": [[349, 444]],
  },
  StartPump: { "claude/session.py": [[340, 358], [403, 476]], "google_ai/session.py": [[445, 468]] },
  EmitTool: { "claude/session.py": [[420, 460]], "google_ai/events.py": [[159, 250]] },
  ReadTool: { "claude/model.py": [[176, 273]], "google_ai/model.py": [[97, 161]] },
  EnterHttp: { "_mcp_bridge.py": [[80, 100]] },
  WaitForResult: { "_mcp_bridge.py": [[309, 343]] },
  Deliver: {
    "_common.py": [[51, 76], [153, 163]], "_mcp_bridge.py": [[344, 364]],
    "claude/session.py": [[315, 330]], "google_ai/session.py": [[360, 378]],
  },
  ReturnHttp: { "_mcp_bridge.py": [[106, 113], [335, 343]] },
  CancelHttp: { "_mcp_bridge.py": [[335, 343], [365, 376]] },
  RejectAmbiguous: {
    "_mcp_bridge.py": [[295, 330]], "claude/session.py": [[440, 460]], "google_ai/events.py": [[220, 250]],
  },
  CompleteTurn: {
    "_mcp_bridge.py": [[279, 285]], "claude/session.py": [[455, 476]], "google_ai/session.py": [[445, 468]],
  },
  FailTurn: {
    "_mcp_bridge.py": [[365, 376]], "claude/session.py": [[460, 476]], "google_ai/session.py": [[450, 468]],
  },
  BeginReset: {
    "claude/session.py": [[145, 189]], "google_ai/session.py": [[111, 157]],
  },
  JoinPump: { "claude/session.py": [[159, 189]], "google_ai/session.py": [[125, 157]] },
  BeginStop: {
    "_mcp_bridge.py": [[249, 260]], "claude/session.py": [[170, 189]], "google_ai/session.py": [[140, 157]],
  },
  FinishStop: { "_mcp_bridge.py": [[258, 268]] },
  TerminalStutter: {},
};

const steps = {
  StartServer: "start the localhost server and wait for readiness",
  ServerReady: "resume startup at the provider connection",
  ConnectBackend: "publish the connected provider session",
  SubmitPrompt: "open a prompt generation and submit the prompt",
  StartPump: "start reading the provider response",
  EmitTool: "register the provider call IDs and queue the tool step",
  ReadTool: "return the next queued tool step to Pydantic AI",
  EnterHttp: "capture the prompt identity at HTTP ingress",
  WaitForResult: "resolve or suspend the HTTP tool handler",
  Deliver: "deliver the Pydantic AI returns to the registered calls",
  ReturnHttp: "resume the handler with the result or cancellation",
  CancelHttp: "revoke the prompt when its HTTP handler is cancelled",
  RejectAmbiguous: "revoke the prompt after observing a duplicate tool and argument key",
  CompleteTurn: "complete the prompt and release its bridge state",
  FailTurn: "report a failed prompt and revoke its bridge state",
  BeginReset: "revoke the prompt and cancel the provider task",
  JoinPump: "drain the tool queue and disconnect the provider",
  BeginStop: "close admission and wait for Uvicorn shutdown",
  FinishStop: "release the server and socket after shutdown",
  TerminalStutter: "the bounded run remains complete",
};

export function step(action, from, to) {
  if (action === "WaitForResult") {
    if (Object.keys(from.http).some((id) => from.http[id] === "ingress" && to.http[id] === "retired")) {
      return "reject a late HTTP request from a retired prompt";
    }
    if (seqValues(to.waiters).length > seqValues(from.waiters).length) {
      return "suspend the HTTP handler on a future";
    }
    return "return the result buffered for this tool and arguments";
  }
  return steps[action];
}
