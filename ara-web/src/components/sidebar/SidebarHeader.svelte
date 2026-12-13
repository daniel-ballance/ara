<script lang="ts">
  import Icon from '../Icon.svelte';

  let { projectName, connectionState, touchOnly, onOpenPalette, onNewThread, onCollapse, onClose }: {
    projectName: string;
    connectionState: 'connected' | 'running' | 'error' | 'idle';
    touchOnly: boolean;
    onOpenPalette?: () => void;
    onNewThread: () => void;
    onCollapse?: () => void;
    onClose?: () => void;
  } = $props();
</script>

<div class="sidebar-header">
  <div class="brand-cluster">
    <span class="brand-mark" aria-hidden="true">A</span>
    <span class="brand-name">Ara</span>
    <span class="status-dot" data-state={connectionState} aria-hidden="true"></span>
  </div>

  <div class="sidebar-header-actions">
    {#if onOpenPalette}
      <button type="button" class="icon-btn" onclick={onOpenPalette} aria-label="Open command palette">
        <Icon name="search" size={17} />
      </button>
    {/if}
    <button
      type="button"
      class="icon-btn"
      onclick={onNewThread}
      aria-label="New thread in {projectName}"
      title="New thread in {projectName}"
    >
      <Icon name="square-pen" size={15} />
    </button>
    {#if onCollapse}
      <button
        type="button"
        class="icon-btn"
        onclick={onCollapse}
        aria-label="Collapse sidebar"
        title={touchOnly ? 'Collapse sidebar' : 'Collapse sidebar (⌘B)'}
      >
        <Icon name="panel-left" size={15} />
      </button>
    {/if}
    {#if onClose}
      <button
        type="button"
        class="icon-btn"
        onclick={onClose}
        aria-label="Close sessions drawer"
        title="Close"
      >
        <Icon name="x" size={16} />
      </button>
    {/if}
  </div>
</div>

<style>
  .sidebar-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    min-block-size: 2.5rem;
    padding: var(--sp-1h) var(--sp-2) var(--sp-1) var(--sp-3);
    flex-shrink: 0;
  }

  .brand-cluster {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    min-inline-size: 0;
  }

  .brand-mark {
    inline-size: 1.5rem;
    block-size: 1.5rem;
    border-radius: var(--r-sm);
    background: var(--accent-surface);
    color: var(--accent-text);
    border: 1px solid var(--accent-border);
    display: grid;
    place-items: center;
    font-size: var(--text-2xs);
    font-weight: 700;
    flex-shrink: 0;
  }

  .brand-name {
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text);
  }

  .sidebar-header-actions {
    display: flex;
    align-items: center;
    gap: 2px;
    flex-shrink: 0;
  }
  @media (max-height: 34rem) {
    .sidebar-header {
      min-block-size: 2.5rem;
      padding-block: var(--sp-1);
    }
  }

  :global(:root:is([data-keyboard-open='true'], [data-vv-pinned='true'])) :global(.sidebar-panel[data-drawer-mode='mobile']) .sidebar-header {
    min-block-size: 2.5rem;
    padding-block: var(--sp-1);
  }
</style>
