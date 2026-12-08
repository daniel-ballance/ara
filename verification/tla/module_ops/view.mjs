export const title = 'Module operational safety';

export function state({
  open,
  autonomyCeiling,
  autonomyMode,
  agentState,
  upstreamRev,
  tileMounted,
  subRefCount,
  pageVisible,
  pageDirty,
  refreshRunning,
  refreshPending,
  execCount,
}) {
  return [
    open ? `open (${autonomyMode}/${autonomyCeiling})` : 'closed',
    `agent ${agentState}`,
    `upstream rev ${upstreamRev}`,
    tileMounted ? `mounted (refs=${subRefCount})` : `unmounted (refs=${subRefCount})`,
    pageVisible ? 'visible' : pageDirty ? 'hidden+dirty' : 'hidden',
    refreshRunning ? (refreshPending ? 'refresh running+pending' : 'refresh running') : 'idle',
    `${execCount} exec(s)`,
  ].join(' · ');
}

const steps = {
  UserSelect: 'user updates per-view PageState selection',
  ModelWriteAgent: 'model writes tainted /agent/* path',
  SetAutonomy: 'operator toggles autonomy mode (observe/assist) under host ceiling',
  LowerCeiling: 'host config or manifest lowers autonomy ceiling to observe',
  AgentRequestWrite: 'agent CodeMode MCP write suspends for operator approval',
  AgentApproveSuccess: 'operator approves agent MCP write and toolset re-admits in assist mode',
  AgentApproveRejected: 'operator denies agent MCP write or observe downgrade blocks re-admission',
  UpstreamDrift: 'upstream NetBox/Kestra state or revision drifts',
  PreviewAction: 'run read-only preview and issue pinned plan_digest challenge',
  RedeemSuccess: 'redeem single-use challenge under matching page_rev and live plan_digest',
  RedeemRejected: 'reject stale, drifted, or observe-blocked challenge',
  EventArrives: 'NetBox changelog/push event routed to visible or dirty page',
  FocusPage: 'operator focuses page and flushes dirty refresh',
  BlurPage: 'operator leaves page',
  FinishRefresh: 'complete bounded read-only refresh',
  UnmountTile: 'unmount module tile and drop subscription refcount to zero',
  Close: 'close quiescent runtime',
  TerminalStutter: 'runtime remains closed',
};

export function step(action) {
  return steps[action] ?? action;
}
