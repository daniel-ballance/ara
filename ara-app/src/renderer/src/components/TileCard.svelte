<script lang="ts">
  import OperationalSurface from '@ara/ui/operational/surface';
  import type { AraAppStore } from '../lib/appStore.svelte';
  import { scopeRoutes } from '../lib/scopeRoutes';
  import type { MountedTile } from '../lib/surfaces';
  import McpAppFrame from './McpAppFrame.svelte';

  let { tile, store }: { tile: MountedTile; store: AraAppStore } = $props();
  const activity = $derived(store.activity.forTile(tile.instanceId, [
    scopeRoutes(store.workspace)?.id ?? '',
    store.workspace?.kind === 'module' ? store.codriverSession.threadId ?? '' : '',
  ]));
</script>

<article class="tile-card" data-size={tile.size} data-surface-id={tile.surfaceId} data-activity={activity?.phase}>
  <header>
    <h3>{tile.title}</h3>
    {#if activity}
      <span class="activity" data-phase={activity.phase} role="status" title={activity.tool}>
        <span class="activity-mark" aria-hidden="true">{activity.phase === 'completed' ? '✓' : activity.phase === 'failed' ? '!' : '●'}</span>
        {activity.phase === 'running' ? `Ara · ${activity.tool}` : activity.phase === 'failed' ? `${activity.tool} failed` : 'Complete'}
      </span>
    {/if}
  </header>
  {#if tile.kind === 'mcp-app' && tile.mcpApp}
    <McpAppFrame title={tile.title} serverName={tile.mcpApp.serverName} resourceUri={tile.mcpApp.resourceUri} />
  {:else if tile.surface}
    <OperationalSurface surface={tile.surface} disabled={store.actionBusy}
      pageState={store.pageState} logBuffers={store.logBuffers}
      onAction={(msg) => void store.dispatchSurfaceAction(tile, msg)}
      onDataChange={(data) => store.updateTileDataModel(tile.instanceId, data)}
      onPageStatePatch={(patch) => void store.patchPageState(patch)}
      onSelectionMirror={(ids) => store.mirrorSelection(ids)}
      onRowActivate={(id) => store.activateRecord(id)}
      onLogRefresh={(id) => void store.loadLogStream(id)}
      onLogBackfill={(id) => void store.loadLogStream(id)} />
  {/if}
</article>

<style>
  .tile-card { display: flex; flex-direction: column; gap: var(--sp-2h); padding: var(--sp-3h); border-radius: var(--r-lg); border: 1px solid var(--border-faint); background: var(--surface); min-inline-size: 0; }
  .tile-card[data-size='wide'] { grid-column: 1 / -1; }
  .tile-card[data-activity='running'] { border-color: var(--accent); }
  header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--sp-1) var(--sp-2); }
  h3 { margin: 0; font-size: var(--text-sm); font-weight: 600; overflow-wrap: anywhere; }
  .activity { font-size: var(--text-xs); border-radius: 1rem; padding: var(--sp-1) var(--sp-2); background: var(--surface-raised); overflow-wrap: anywhere; }
  .activity[data-phase='running'] { color: var(--accent); }
  .activity[data-phase='completed'] { color: var(--ok); }
  .activity[data-phase='failed'] { color: var(--warn); background: var(--warning-surface); }
  @media (prefers-reduced-motion: no-preference) {
    .activity[data-phase='running'] .activity-mark { animation: pulse 1.4s ease-in-out infinite alternate; }
    .activity[data-phase='completed'] { animation: fade 4s linear forwards; }
  }
  @keyframes pulse { from { opacity: .4; } to { opacity: 1; } }
  @keyframes fade { 0%, 75% { opacity: 1; } 100% { opacity: 0; } }
</style>
