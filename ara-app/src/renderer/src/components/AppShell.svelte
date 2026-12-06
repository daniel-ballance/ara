<script lang="ts">
  import OperationalConfirmDialog from '@ara/ui/operational/confirm-dialog';
  import OperationalSurface from '@ara/ui/operational/surface';
  import type { AraAppStore } from '../lib/appStore.svelte';
  import CopilotDrawer from './CopilotDrawer.svelte';
  import OmnibarDialog, { type OmnibarCommand } from './OmnibarDialog.svelte';

  interface Props {
    store: AraAppStore;
  }

  let { store }: Props = $props();
  let showConnectForm = $state(false);
  let urlDraft = $state('');
  let tokenDraft = $state('');

  $effect(() => {
    if (store.status?.serverUrl && !urlDraft) {
      urlDraft = store.status.serverUrl;
    }
  });

  const masterTiles = $derived(store.tiles.filter((t) => t.role === 'master'));
  const detailTiles = $derived(store.tiles.filter((t) => t.role === 'detail'));
  const useSplitMasterDetail = $derived(
    store.layoutMode === 'master-detail' && masterTiles.length > 0 && detailTiles.length > 0,
  );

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
    cmds.push(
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
        id: 'copilot:toggle',
        group: 'Copilot',
        label: store.copilotOpen ? 'Hide Copilot drawer' : 'Open Copilot drawer',
        run: () => store.toggleCopilot(),
      },
    );
    return cmds;
  });

  function submitConnection(e: SubmitEvent) {
    e.preventDefault();
    void store.connect(urlDraft, tokenDraft);
    tokenDraft = '';
    showConnectForm = false;
  }
</script>

<div class="shell-grid" data-copilot={store.copilotOpen ? 'open' : 'closed'}>
  <header class="shell-header">
    <div class="header-left">
      <strong class="brand">Ara Console</strong>
      <code class="route-pill" data-testid="active-route">{store.activeRoute}</code>
    </div>

    <div class="header-controls">
      {#if store.status}
        <span
          class="security-badge"
          data-mode={store.status.storageMode}
          data-testid="storage-mode"
          title={`Token storage backend: ${store.status.backend}`}
        >
          {store.status.storageMode === 'keychain' ? 'Keychain' : 'Session Memory'}
        </span>
      {/if}

      <div class="segmented" role="group" aria-label="Autonomy mode">
        <button
          type="button"
          class="seg-btn"
          aria-pressed={store.autonomyMode === 'observe'}
          data-testid="autonomy-observe"
          onclick={() => void store.setAutonomyMode('observe')}
        >
          Observe
        </button>
        <button
          type="button"
          class="seg-btn"
          aria-pressed={store.autonomyMode === 'assist'}
          data-testid="autonomy-assist"
          onclick={() => void store.setAutonomyMode('assist')}
        >
          Assist
        </button>
      </div>

      <div class="segmented" role="group" aria-label="Workspace layout">
        <button
          type="button"
          class="seg-btn"
          aria-pressed={store.layoutMode === 'dashboard'}
          data-testid="layout-dashboard"
          onclick={() => store.setLayoutMode('dashboard')}
        >
          Dashboard
        </button>
        <button
          type="button"
          class="seg-btn"
          aria-pressed={store.layoutMode === 'master-detail'}
          data-testid="layout-master-detail"
          onclick={() => store.setLayoutMode('master-detail')}
        >
          Master-Detail
        </button>
      </div>

      <button
        type="button"
        class="toolbar-btn"
        data-testid="omnibar-trigger"
        onclick={() => (store.omnibarOpen = true)}
      >
        Interact <kbd>Ctrl+K</kbd>
      </button>

      <button
        type="button"
        class="toolbar-btn"
        data-testid="copilot-trigger"
        aria-pressed={store.copilotOpen}
        onclick={() => store.toggleCopilot()}
      >
        Copilot
      </button>
    </div>
  </header>

  <nav class="shell-sidebar" aria-label="Live modules">
    <div class="sidebar-section">
      <div class="sidebar-heading-row">
        <h2 class="sidebar-heading">Modules</h2>
        <button type="button" class="link-btn" onclick={() => void store.refreshSurfaces()}>
          Refresh
        </button>
      </div>
      <ul class="module-list">
        {#each store.templates as tpl (tpl.name)}
          <li>
            <button
              type="button"
              class="module-item"
              data-active={store.activeModuleId === tpl.name ? 'true' : undefined}
              data-testid={`module-nav-${tpl.name}`}
              onclick={() => void store.openModule(tpl.name)}
            >
              <span class="module-title">{tpl.title || tpl.name}</span>
              <span class="module-slug">{tpl.name}</span>
            </button>
          </li>
        {:else}
          <li class="sidebar-empty">No saved modules found.</li>
        {/each}
      </ul>
    </div>

    <div class="sidebar-footer">
      <div class="conn-row">
        <span class="conn-dot" data-connected={store.connected ? 'true' : 'false'}></span>
        <span class="conn-url">{store.status?.serverUrl || 'Disconnected'}</span>
      </div>
      <button type="button" class="link-btn" onclick={() => (showConnectForm = !showConnectForm)}>
        {showConnectForm ? 'Hide Server' : 'Server Settings'}
      </button>
      {#if showConnectForm}
        <form class="conn-form" onsubmit={submitConnection}>
          <label class="conn-field">
            <span>Server URL</span>
            <input type="url" bind:value={urlDraft} required />
          </label>
          <label class="conn-field">
            <span>Bearer Token (stored in main only)</span>
            <input type="password" bind:value={tokenDraft} placeholder="Leave blank to keep" />
          </label>
          <button type="submit" class="toolbar-btn">Reconnect</button>
        </form>
      {/if}
    </div>
  </nav>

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
              <OperationalSurface
                surface={tile.surface}
                disabled={store.actionBusy}
                pageState={store.pageState}
                onAction={(msg) => void store.dispatchSurfaceAction(tile, msg)}
                onDataChange={(dm) => store.updateTileDataModel(tile.instanceId, dm)}
                onPageStatePatch={(patch) => void store.patchPageState(patch)}
                onSelectionMirror={(ids) => store.mirrorSelection(ids)}
                onRowActivate={(id) => store.activateRecord(id)}
              />
            </article>
          {/each}
        </section>

        <section class="split-detail" aria-label="Record details and actions">
          {#each detailTiles as tile (tile.instanceId)}
            <article class="tile-card" data-surface-id={tile.surfaceId}>
              <header class="tile-head">
                <h3 class="tile-title">{tile.title}</h3>
              </header>
              <OperationalSurface
                surface={tile.surface}
                disabled={store.actionBusy}
                pageState={store.pageState}
                onAction={(msg) => void store.dispatchSurfaceAction(tile, msg)}
                onDataChange={(dm) => store.updateTileDataModel(tile.instanceId, dm)}
                onPageStatePatch={(patch) => void store.patchPageState(patch)}
                onSelectionMirror={(ids) => store.mirrorSelection(ids)}
                onRowActivate={(id) => store.activateRecord(id)}
              />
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
            <OperationalSurface
              surface={tile.surface}
              disabled={store.actionBusy}
              pageState={store.pageState}
              onAction={(msg) => void store.dispatchSurfaceAction(tile, msg)}
              onDataChange={(dm) => store.updateTileDataModel(tile.instanceId, dm)}
              onPageStatePatch={(patch) => void store.patchPageState(patch)}
              onSelectionMirror={(ids) => store.mirrorSelection(ids)}
              onRowActivate={(id) => store.activateRecord(id)}
            />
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

  .shell-header {
    grid-area: header;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2h);
    padding: var(--sp-2) var(--sp-4);
    border-block-end: 1px solid var(--border-faint);
    background: var(--surface);
  }

  .header-left,
  .header-controls {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--sp-2);
  }

  .brand {
    font-size: var(--text-sm);
    letter-spacing: 0.01em;
  }

  .route-pill {
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    padding: 2px var(--sp-2);
    border-radius: var(--r-sm);
    background: var(--surface-raised);
    border: 1px solid var(--border-faint);
    color: var(--text-muted);
  }

  .security-badge {
    font-size: var(--text-2xs);
    font-weight: 600;
    padding: 2px var(--sp-2);
    border-radius: var(--r-full);
    background: var(--success-surface);
    color: var(--ok);
  }

  .security-badge[data-mode='session-memory'] {
    background: var(--warning-surface);
    color: var(--warn);
  }

  .segmented {
    display: inline-flex;
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    overflow: hidden;
  }

  .seg-btn {
    padding: var(--sp-1) var(--sp-2h);
    border: 0;
    background: transparent;
    color: var(--text-muted);
    font-size: var(--text-xs);
    cursor: pointer;
  }

  .seg-btn[aria-pressed='true'] {
    background: var(--accent-surface);
    color: var(--accent);
    font-weight: 600;
  }

  .toolbar-btn {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1h);
    padding: var(--sp-1) var(--sp-2h);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--surface-raised);
    color: var(--text);
    font-size: var(--text-xs);
    cursor: pointer;
  }

  .toolbar-btn kbd {
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .shell-sidebar {
    grid-area: sidebar;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    min-block-size: 0;
    border-inline-end: 1px solid var(--border-faint);
    background: var(--surface);
    padding: var(--sp-3);
    gap: var(--sp-3);
  }

  .sidebar-section {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
    min-block-size: 0;
    overflow-y: auto;
    scrollbar-gutter: stable;
    overscroll-behavior: contain;
  }

  .sidebar-heading-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }

  .sidebar-heading {
    margin: 0;
    font-size: var(--text-2xs);
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--text-muted);
  }

  .module-list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
  }

  .module-item {
    inline-size: 100%;
    display: flex;
    flex-direction: column;
    gap: 2px;
    padding: var(--sp-2);
    border-radius: var(--r-md);
    border: 1px solid transparent;
    background: transparent;
    text-align: start;
    cursor: pointer;
  }

  .module-item[data-active='true'] {
    background: var(--accent-surface);
    border-color: var(--accent-border);
  }

  .module-title {
    font-size: var(--text-sm);
    font-weight: 500;
  }

  .module-slug {
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .sidebar-empty {
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .sidebar-footer {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
    padding-block-start: var(--sp-2h);
    border-block-start: 1px solid var(--border-faint);
  }

  .conn-row {
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .conn-dot {
    inline-size: 8px;
    block-size: 8px;
    border-radius: var(--r-full);
    background: var(--err);
    flex-shrink: 0;
  }

  .conn-dot[data-connected='true'] {
    background: var(--ok);
  }

  .conn-url {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .conn-form {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
    padding-block-start: var(--sp-1);
  }

  .conn-field {
    display: flex;
    flex-direction: column;
    gap: 4px;
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .conn-field input {
    padding: var(--sp-1) var(--sp-2);
    border-radius: var(--r-sm);
    border: 1px solid var(--border);
    background: var(--bg);
    color: var(--text);
    font-size: var(--text-xs);
  }

  .link-btn {
    border: 0;
    background: transparent;
    color: var(--accent);
    font-size: var(--text-xs);
    cursor: pointer;
    padding: 0;
    align-self: flex-start;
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
