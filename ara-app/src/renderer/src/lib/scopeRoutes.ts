export type Workspace = { kind: 'module'; moduleId: string } | { kind: 'chat'; threadId: string | null };

export function scopeRoutes(workspace: Workspace | null) {
  if (!workspace) return null;
  const id = workspace.kind === 'module' ? `mod:${workspace.moduleId}` : workspace.threadId;
  if (!id) return null;
  const base = workspace.kind === 'module'
    ? `/modules/${encodeURIComponent(workspace.moduleId)}`
    : `/threads/${encodeURIComponent(id)}`;
  return {
    id,
    surfaces: `${base}/surfaces`,
    surfaceAction: `${base}/surface-action`,
    events: `/events?thread_id=${encodeURIComponent(id)}`,
    saveTemplate: workspace.kind === 'chat' ? `${base}/surfaces/save-template` : null,
  };
}
