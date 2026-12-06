export const title = 'Canvas co-driving';

export function state({ calls, generation, revision, trusted, live, loading, resultWriter }) {
  const active = Object.values(calls ?? {}).map(
    (call) => `${call.client}: ${call.phase} (tool generation ${call.pinnedGen})`,
  );
  return [
    `Generation ${generation}, revision ${revision}, ${trusted ? 'trusted' : 'untrusted'}`,
    live ? 'tile is live' : 'tile dismissed',
    active.length ? active.join(', ') : 'no calls',
    loading ? `call ${loading} owns loading` : 'loading cleared',
    resultWriter ? `call ${resultWriter} wrote result` : 'no result',
  ].join(' · ');
}

const steps = {
  Resolve: 'resolve the current MCP tool generation',
  Issue: 'issue a scoped confirmation token',
  Admit: 'consume the token and lease the pinned handle',
  Edit: 'change Canvas content revision',
  RevokeTrust: 'revoke workspace trust',
  Reload: 'commit a replacement MCP generation',
  Tick: 'advance the token clock',
  Dismiss: 'dismiss the Canvas tile',
  Finish: 'settle a tool call and apply owned paths',
  Cancel: 'cancel a tool call and clear owned loading',
  Close: 'close the quiescent runtime',
  Terminal: 'runtime remains closed',
};

export function step(action) {
  return steps[action] ?? action;
}
