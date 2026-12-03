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
  StartServer: { "_mcp_bridge.py": [[201, 243]] },
  ServerReady: {
    "_mcp_bridge.py": [[238, 243]],
    "claude/model.py": [[361, 390]],
    "google_ai/model.py": [[503, 527]],
  },
  ConnectBackend: { "claude/model.py": [[388, 408]], "google_ai/model.py": [[517, 618]] },
  SubmitPrompt: {
    "_mcp_bridge.py": [[270, 271]], "claude/model.py": [[446, 459]], "google_ai/model.py": [[649, 676]],
  },
  StartPump: { "claude/model.py": [[457, 468]], "google_ai/model.py": [[674, 684]] },
  EmitTool: { "claude/model.py": [[471, 483]], "google_ai/model.py": [[295, 322]] },
  ReadTool: { "claude/model.py": [[522, 526], [563, 574]], "google_ai/model.py": [[701, 702], [736, 746]] },
  EnterHttp: { "_mcp_bridge.py": [[80, 99]] },
  WaitForResult: { "_mcp_bridge.py": [[303, 325]] },
  Deliver: {
    "_common.py": [[30, 60], [90, 99]], "_mcp_bridge.py": [[338, 357]],
    "claude/model.py": [[427, 431]], "google_ai/model.py": [[636, 640]],
  },
  ReturnHttp: { "_mcp_bridge.py": [[106, 112], [322, 336]] },
  CancelHttp: { "_mcp_bridge.py": [[327, 336], [359, 369]] },
  RejectAmbiguous: {
    "_mcp_bridge.py": [[289, 320]], "claude/model.py": [[516, 520]], "google_ai/model.py": [[311, 315]],
  },
  CompleteTurn: {
    "_mcp_bridge.py": [[273, 278]], "claude/model.py": [[489, 509]], "google_ai/model.py": [[680, 690]],
  },
  FailTurn: {
    "_mcp_bridge.py": [[359, 369]], "claude/model.py": [[497, 520]], "google_ai/model.py": [[687, 699]],
  },
  BeginReset: {
    "claude/model.py": [[295, 303], [391, 398], [433, 444], [456, 460], [808, 815]],
    "google_ai/model.py": [[416, 424], [600, 607], [642, 650], [872, 879]],
  },
  JoinPump: { "claude/model.py": [[299, 314]], "google_ai/model.py": [[419, 444]] },
  BeginStop: {
    "_mcp_bridge.py": [[245, 252]], "claude/model.py": [[316, 321]], "google_ai/model.py": [[444, 451]],
  },
  FinishStop: { "_mcp_bridge.py": [[250, 262]] },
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
