<script lang="ts">
  import OperationalConfirmDialog from '@ara/ui/operational/confirm-dialog';
  import type { AraAppStore } from '../lib/appStore.svelte';
  import { omnibarCommands } from '../lib/omnibarCommands';
  import AuditDrawer from './AuditDrawer.svelte';
  import ChatCanvasStage from './ChatCanvasStage.svelte';
  import ConnectionsDialog from './ConnectionsDialog.svelte';
  import CopilotDrawer from './CopilotDrawer.svelte';
  import ModuleSidebar from './ModuleSidebar.svelte';
  import OmnibarDialog from './OmnibarDialog.svelte';
  import SaveModuleDialog from './SaveModuleDialog.svelte';
  import ShellHeader from './ShellHeader.svelte';
  import TileCard from './TileCard.svelte';

  let { store }: { store: AraAppStore } = $props();

  const masterTiles = $derived(store.tiles.filter((tile) => tile.role === 'master'));
  const wideSummaryTiles = $derived(store.tiles.filter((tile) => tile.role === 'detail' && tile.size === 'wide'));
  const detailTiles = $derived(store.tiles.filter((tile) => tile.role === 'detail' && tile.size !== 'wide'));
  const split = $derived(
    store.layoutMode === 'master-detail'
      && masterTiles.length > 0
      && (detailTiles.length > 0 || wideSummaryTiles.length > 0),
  );
  const showCopilot = $derived(store.workspace?.kind === 'module' && store.copilotOpen);
</script>

<div class="shell-grid" data-copilot={showCopilot || store.auditOpen ? 'open' : 'closed'}>
  <ShellHeader {store} />
  <ModuleSidebar {store} />

  <main class="shell-main" data-layout={store.layoutMode} data-workspace={store.workspace?.kind}>
    {#if store.notice}
      <div class="notice-bar" data-tone={store.notice.tone} role="status" data-testid="notice-bar">
        <span>{store.notice.text}</span>
        <div class="notice-actions">
          {#if store.notice.action}
            <button type="button" class="link-btn" onclick={store.notice.action.run}>{store.notice.action.label}</button>
          {/if}
          <button type="button" class="link-btn" onclick={() => store.dismissNotice()}>Dismiss</button>
        </div>
      </div>
    {/if}

    {#if store.workspace?.kind === 'chat'}
      {#key store.chatWorkspaceSession.resetVersion}
        <ChatCanvasStage {store} />
      {/key}
    {:else if store.loading && !store.tiles.length}
      <div class="empty-stage">Loading module…</div>
    {:else if !store.tiles.length}
      <div class="empty-stage">Select a module or start a chat.</div>
    {:else if split}
      <div class="split-stage" data-single-body={detailTiles.length === 0 ? 'true' : undefined} data-testid="stage-master-detail">
        {#if wideSummaryTiles.length > 0}
          <section class="split-summary" aria-label="Overview">
            {#each wideSummaryTiles as tile (tile.instanceId)}<TileCard {tile} {store} />{/each}
          </section>
        {/if}
        <section class="split-master" aria-label="Master list">
          {#each masterTiles as tile (tile.instanceId)}<TileCard {tile} {store} />{/each}
        </section>
        {#if detailTiles.length > 0}
          <section class="split-detail" aria-label="Record details and actions">
            {#each detailTiles as tile (tile.instanceId)}<TileCard {tile} {store} />{/each}
          </section>
        {/if}
      </div>
    {:else}
      <div class="dashboard-stage" data-testid="stage-dashboard">
        {#each store.tiles as tile (tile.instanceId)}<TileCard {tile} {store} />{/each}
      </div>
    {/if}
  </main>

  {#if showCopilot}
    <CopilotDrawer {store} />
  {:else if store.auditOpen}
    <AuditDrawer entries={store.auditEntries} onRefresh={() => void store.refreshAudit()}
      onClose={() => { store.auditOpen = false; }} />
  {/if}
</div>

<OperationalConfirmDialog confirmation={store.pendingConfirmation?.confirmation ?? null}
  onConfirm={() => void store.confirmPendingAction()} onCancel={() => store.cancelPendingAction()} />

<OmnibarDialog open={store.omnibarOpen} commands={omnibarCommands(store)} onClose={() => { store.omnibarOpen = false; }} />
{#if store.saveModuleOpen}<SaveModuleDialog {store} />{/if}
{#if store.connectionsOpen}<ConnectionsDialog {store} />{/if}

<style>
  .shell-grid {
    display: grid;
    inline-size: 100%;
    block-size: 100%;
    grid-template-rows: auto 1fr;
    grid-template-columns: clamp(9rem, 20vi, 15rem) minmax(0, 1fr);
    grid-template-areas:
      'header header'
      'sidebar main';
    background: var(--bg);
  }

  .shell-grid[data-copilot='open'] {
    grid-template-columns: clamp(9rem, 20vi, 15rem) minmax(0, 1fr) auto;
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

  .shell-main[data-workspace='chat'] { overflow: hidden; }

  .notice-actions { display: flex; flex-wrap: wrap; gap: var(--sp-2); }

  @media (width < 820px) {
    .shell-grid[data-copilot='open'] {
      grid-template-columns: clamp(9rem, 20vi, 15rem) minmax(0, 1fr);
      grid-template-areas: 'header header' 'sidebar main';
      position: relative;
    }
    .shell-grid[data-copilot='open'] > :global(aside[aria-label]) {
      position: absolute;
      inset-inline-end: 0;
      inset-block: 0;
      block-size: 100%;
      z-index: 2;
    }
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

  .split-stage[data-single-body='true'] {
    grid-template-columns: minmax(0, 1fr);
  }

  .split-summary {
    grid-column: 1 / -1;
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    min-inline-size: 0;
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
    grid-template-columns: repeat(auto-fit, minmax(min(22rem, 100%), 1fr));
    gap: var(--sp-3h);
    align-items: start;
  }

</style>
