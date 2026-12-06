<script lang="ts">
  import OperationalConfirmDialog from '@ara/ui/operational/confirm-dialog';
  import OperationalSurface from '@ara/ui/operational/surface';
  import type { AraAppStore } from '../lib/appStore.svelte';
  import type { MountedTile } from '../lib/surfaces';
  import AuditDrawer from './AuditDrawer.svelte';
  import CopilotDrawer from './CopilotDrawer.svelte';
  import McpAppFrame from './McpAppFrame.svelte';
  import ModuleSidebar from './ModuleSidebar.svelte';
  import OmnibarDialog, { type OmnibarCommand } from './OmnibarDialog.svelte';
  import ShellHeader from './ShellHeader.svelte';

  interface Props {
    store: AraAppStore;
  }

  let { store }: Props = $props();

  const masterTiles = $derived(store.tiles.filter((t) => t.role === 'master'));
  const detailTiles = $derived(store.tiles.filter((t) => t.role === 'detail'));
  const useSplitMasterDetail = $derived(
    store.layoutMode === 'master-detail' && masterTiles.length > 0 && detailTiles.length > 0,
  );
  const sideDrawerOpen = $derived(store.copilotOpen || store.auditOpen);

  const omnibarCommands = $derived.by<OmnibarCommand[]>(() => {
    const cmds: OmnibarCommand[] = [];
    for (const tpl of store.templates) {
      cmds.push({
        id: `mod:${tpl.name}`,
        group: 'Module',
        label: tpl.title || tpl.name,
        hint: tpl.name,
        run: () => void store.openModule(tpl.name),
      });
    }
    for (const env of store.status?.environments ?? []) {
      cmds.push({
        id: `env:${env.name}`,
        group: 'Env',
        label: `Switch to ${env.label}`,
        hint: env.name === store.status?.activeEnv ? 'active' : env.serverUrl,
        run: () => void store.switchEnvironment(env.name),
      });
    }
    cmds.push(
      {
        id: 'window:tearout',
        group: 'Window',
        label: 'Tear out active module into new window',
        hint: store.viewId,
        run: () => void store.tearOutModule(),
      },
      {
        id: 'layout:dashboard',
        group: 'Layout',
        label: 'Switch to Dashboard layout',
        hint: store.layoutMode === 'dashboard' ? 'active' : undefined,
        run: () => store.setLayoutMode('dashboard'),
      },
      {
        id: 'layout:master-detail',
        group: 'Layout',
        label: 'Switch to Master-Detail layout',
        hint: store.layoutMode === 'master-detail' ? 'active' : undefined,
        run: () => store.setLayoutMode('master-detail'),
      },
      {
        id: 'autonomy:observe',
        group: 'Autonomy',
        label: 'Set Observe mode (read-only)',
        hint: store.autonomyMode === 'observe' ? 'active' : undefined,
        run: () => void store.setAutonomyMode('observe'),
      },
      {
        id: 'autonomy:assist',
        group: 'Autonomy',
        label: 'Set Assist mode (guarded writes)',
        hint: store.autonomyMode === 'assist' ? 'active' : undefined,
        run: () => void store.setAutonomyMode('assist'),
      },
      {
        id: 'action:refresh',
        group: 'Module',
        label: 'Refresh active module surfaces',
        run: () => void store.refreshSurfaces(),
      },
      {
        id: 'audit:toggle',
        group: 'Audit',
        label: store.auditOpen ? 'Hide Audit Ledger' : 'Open Audit Ledger',
        run: () => store.toggleAudit(),
      },
      {
        id: 'copilot:toggle',
        group: 'Copilot',
        label: store.copilotOpen ? 'Hide Copilot drawer' : 'Open Copilot drawer',
        run: () => store.toggleCopilot(),
      },
    );
    return cmds;
  });
</script>

{#snippet tileBody(tile: MountedTile)}
  {#if tile.kind === 'mcp-app' && tile.mcpApp}
    <McpAppFrame
      title={tile.title}
      serverName={tile.mcpApp.serverName}
      resourceUri={tile.mcpApp.resourceUri}
    />
  {:else if tile.surface}
    <OperationalSurface
      surface={tile.surface}
      disabled={store.actionBusy}
      pageState={store.pageState}
      logBuffers={store.logBuffers}
      onAction={(msg) => void store.dispatchSurfaceAction(tile, msg)}
      onDataChange={(dm) => store.updateTileDataModel(tile.instanceId, dm)}
      onPageStatePatch={(patch) => void store.patchPageState(patch)}
      onSelectionMirror={(ids) => store.mirrorSelection(ids)}
      onRowActivate={(id) => store.activateRecord(id)}
      onLogRefresh={(sid) => void store.loadLogStream(sid, 0)}
      onLogBackfill={(sid) => void store.loadLogStream(sid, 0)}
    />
  {/if}
{/snippet}

<div class="shell-grid" data-copilot={sideDrawerOpen ? 'open' : 'closed'}>
  <ShellHeader {store} />
  <ModuleSidebar {store} />

  <main class="shell-main" data-layout={store.layoutMode}>
    {#if store.notice}
      <div class="notice-bar" data-tone={store.notice.tone} role="status" data-testid="notice-bar">
        <span>{store.notice.text}</span>
        <button type="button" class="link-btn" onclick={() => (store.notice = null)}>Dismiss</button>
      </div>
    {/if}

    {#if store.loading && store.tiles.length === 0}
      <div class="empty-stage">Loading live module...</div>
    {:else if store.tiles.length === 0}
      <div class="empty-stage">Select a saved live module from the sidebar or press Ctrl+K.</div>
    {:else if useSplitMasterDetail}
      <div class="split-stage" data-testid="stage-master-detail">
        <section class="split-master" aria-label="Master list">
          {#each masterTiles as tile (tile.instanceId)}
            <article class="tile-card" data-surface-id={tile.surfaceId}>
              <header class="tile-head">
                <h3 class="tile-title">{tile.title}</h3>
              </header>
              {@render tileBody(tile)}
            </article>
          {/each}
        </section>

        <section class="split-detail" aria-label="Record details and actions">
          {#each detailTiles as tile (tile.instanceId)}
            <article class="tile-card" data-surface-id={tile.surfaceId}>
              <header class="tile-head">
                <h3 class="tile-title">{tile.title}</h3>
              </header>
              {@render tileBody(tile)}
            </article>
          {/each}
        </section>
      </div>
    {:else}
      <div class="dashboard-stage" data-testid="stage-dashboard">
        {#each store.tiles as tile (tile.instanceId)}
          <article class="tile-card" data-size={tile.size} data-surface-id={tile.surfaceId}>
            <header class="tile-head">
              <h3 class="tile-title">{tile.title}</h3>
            </header>
            {@render tileBody(tile)}
          </article>
        {/each}
      </div>
    {/if}
  </main>

  {#if store.copilotOpen}
    <CopilotDrawer
      route={store.activeRoute}
      autonomyMode={store.autonomyMode}
      selectedCount={store.selectedCount}
      messages={store.copilotMessages}
      streaming={store.copilotStreaming}
      onSend={(text) => void store.sendCopilotPrompt(text)}
      onClose={() => (store.copilotOpen = false)}
    />
  {:else if store.auditOpen}
    <AuditDrawer
      entries={store.auditEntries}
      onRefresh={() => void store.refreshAudit()}
      onClose={() => (store.auditOpen = false)}
    />
  {/if}
</div>

<OperationalConfirmDialog
  confirmation={store.pendingConfirmation?.confirmation ?? null}
  onConfirm={() => void store.confirmPendingAction()}
  onCancel={() => store.cancelPendingAction()}
/>

<OmnibarDialog
  open={store.omnibarOpen}
  commands={omnibarCommands}
  onClose={() => (store.omnibarOpen = false)}
/>

<style>
  .shell-grid {
    display: grid;
    inline-size: 100%;
    block-size: 100%;
    grid-template-rows: auto 1fr;
    grid-template-columns: 15rem minmax(0, 1fr);
    grid-template-areas:
      'header header'
      'sidebar main';
    background: var(--bg);
  }

  .shell-grid[data-copilot='open'] {
    grid-template-columns: 15rem minmax(0, 1fr) auto;
    grid-template-areas:
      'header header header'
      'sidebar main copilot';
  }

  .shell-main {
    grid-area: main;
    container: workspace / inline-size;
    min-inline-size: 0;
    min-block-size: 0;
    overflow-y: auto;
    scrollbar-gutter: stable;
    overscroll-behavior: contain;
    padding: var(--sp-4);
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
  }

  .notice-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-3);
    padding: var(--sp-2) var(--sp-3);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--surface-raised);
    font-size: var(--text-xs);
  }

  .notice-bar[data-tone='ok'] {
    border-color: var(--ok);
    background: var(--success-surface);
  }

  .notice-bar[data-tone='warn'] {
    border-color: var(--warn);
    background: var(--warning-surface);
  }

  .notice-bar[data-tone='err'] {
    border-color: var(--err);
    background: var(--error-surface);
  }

  .link-btn {
    border: 0;
    background: transparent;
    color: var(--accent);
    font-size: var(--text-xs);
    cursor: pointer;
    padding: 0;
  }

  .empty-stage {
    display: grid;
    place-items: center;
    min-block-size: 16rem;
    color: var(--text-muted);
    font-size: var(--text-sm);
  }

  .split-stage {
    display: grid;
    grid-template-columns: minmax(0, 1.35fr) minmax(0, 1fr);
    gap: var(--sp-3h);
    align-items: start;
  }

  @container workspace (inline-size < 780px) {
    .split-stage {
      grid-template-columns: minmax(0, 1fr);
    }
  }

  .split-master,
  .split-detail {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    min-inline-size: 0;
  }

  .dashboard-stage {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(22rem, 1fr));
    gap: var(--sp-3h);
    align-items: start;
  }

  .tile-card {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2h);
    padding: var(--sp-3h);
    border-radius: var(--r-lg);
    border: 1px solid var(--border-faint);
    background: var(--surface);
    min-inline-size: 0;
  }

  .tile-card[data-size='wide'] {
    grid-column: 1 / -1;
  }

  .tile-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }

  .tile-title {
    margin: 0;
    font-size: var(--text-sm);
    font-weight: 600;
  }
</style>
