<script lang="ts">
  import Icon from './Icon.svelte';

  interface Props {
    title: string;
    projectMode: 'code' | 'chat';
    agentName?: string;
    contextCount: number;
    contextOpen: boolean;
    onToggleContext?: () => void;
    sidebarCollapsed: boolean;
    changedFileCount: number;
    filesDrawerOpen: boolean;
    canvasTileCount: number;
    canvasUnreadCount: number;
    stageOpen: boolean;
    stageMode: 'split' | 'tabs';
    stageMobileTab: 'chat' | 'canvas';
    hasMessages: boolean;
    hasWorkGroups: boolean;
    allWorkExpanded: boolean;
    isRunning: boolean;
    authRequired: boolean;
    onOpenPalette: () => void;
    onFork: () => void;
    onToggleFilesDrawer?: () => void;
    onToggleStage?: () => void;
    onSelectStageTab?: (tab: 'chat' | 'canvas') => void;
    onToggleAllWork: () => void;
    onOpenSettings: () => void;
    touchOnly: boolean;
  }

  let {
    title, projectMode, agentName, contextCount, contextOpen, onToggleContext, sidebarCollapsed, changedFileCount, filesDrawerOpen, canvasTileCount, canvasUnreadCount, stageOpen, stageMode, stageMobileTab, hasMessages, hasWorkGroups, allWorkExpanded, isRunning, authRequired, onOpenPalette, onFork, onToggleFilesDrawer, onToggleStage, onSelectStageTab, onToggleAllWork, onOpenSettings, touchOnly,
  }: Props = $props();

  const changedFilesWord = $derived(changedFileCount === 1 ? 'file' : 'files');
  const canvasAccessibleName = $derived(
    canvasTileCount > 0
      ? `Canvas ${canvasTileCount}, ${stageOpen ? 'hide' : 'show'} panel`
      : `Canvas, ${stageOpen ? 'hide' : 'show'} panel`,
  );
  const canvasTitle = $derived(
    stageOpen
      ? 'Hide Canvas'
      : canvasTileCount > 0
        ? `Show Canvas (${canvasTileCount} ${canvasTileCount === 1 ? 'tile' : 'tiles'})`
        : 'Show Canvas',
  );
</script>

<div class="header-right">
  {#if canvasTileCount > 0 || stageOpen}
    {#if stageMode === 'tabs' && onSelectStageTab}
      <div class="stage-switcher" role="tablist" aria-label="Switch between Chat and Canvas">
        <button
          type="button"
          role="tab"
          class="stage-tab-btn"
          aria-selected={stageMobileTab === 'chat'}
          data-active={stageMobileTab === 'chat'}
          onclick={() => onSelectStageTab('chat')}
        >
          Chat
        </button>
        <button
          type="button"
          role="tab"
          class="stage-tab-btn"
          aria-selected={stageMobileTab === 'canvas'}
          data-active={stageMobileTab === 'canvas'}
          onclick={() => onSelectStageTab('canvas')}
        >
          <span>Canvas</span>
          {#if canvasTileCount > 0}
            <span class="stage-tab-count">{canvasTileCount}</span>
          {/if}
          {#if canvasUnreadCount > 0 && stageMobileTab !== 'canvas'}
            <span
              class="stage-unread-dot"
              aria-label={`${canvasUnreadCount} unread Canvas ${canvasUnreadCount === 1 ? 'update' : 'updates'}`}
            ></span>
          {/if}
        </button>
      </div>
    {:else if onToggleStage}
      <button
        type="button"
        class="canvas-trigger badge-anchor"
        data-active={stageOpen}
        onclick={onToggleStage}
        aria-pressed={stageOpen}
        aria-label={canvasAccessibleName}
        title={canvasTitle}
      >
        <Icon name="layout-dashboard" size={14} />
        <span class="canvas-trigger-label">Canvas</span>
        {#if canvasTileCount > 0}
          <span class="files-count">{canvasTileCount}</span>
        {/if}
        {#if canvasUnreadCount > 0 && !stageOpen}
          <span class="stage-unread-dot" aria-hidden="true"></span>
        {/if}
      </button>
    {/if}
  {/if}

  {#if projectMode === 'chat' && agentName}
    <span class="scratch-chip" title="Active agent">{agentName}</span>
  {/if}
  {#if projectMode === 'chat' && onToggleContext}
    <button type="button" class="files-trigger" aria-label="Toggle project context" aria-expanded={contextOpen}
      data-active={contextOpen} onclick={onToggleContext} title="Project context">
      <Icon name="file-text" size={16} />
      {#if contextCount}<span class="files-count">{contextCount}</span>{/if}
    </button>
  {/if}
  {#if onToggleFilesDrawer && (changedFileCount > 0 || filesDrawerOpen)}
    <button
      type="button"
      class="files-trigger"
      data-active={filesDrawerOpen}
      onclick={onToggleFilesDrawer}
      aria-label={`${changedFileCount} changed ${changedFilesWord}, toggle drawer`}
      title={`${changedFileCount} changed ${changedFilesWord}`}
    >
      <Icon name="file-diff" size={14} />
      {#if changedFileCount > 0}
        <span class="files-count">{changedFileCount}</span>
      {/if}
    </button>
  {/if}

  {#if hasWorkGroups}
    <button
      type="button"
      class="icon-btn compact-hide"
      onclick={onToggleAllWork}
      aria-label={allWorkExpanded ? 'Collapse all tool work' : 'Expand all tool work'}
      title={allWorkExpanded
        ? touchOnly
          ? 'Collapse all work'
          : 'Collapse all work (⌘.)'
        : touchOnly
          ? 'Expand all work'
          : 'Expand all work (⌘.)'}
    >
      <Icon name="chevrons-up-down" size={15} />
    </button>
  {/if}

  {#if hasMessages}
    <button
      type="button"
      class="icon-btn compact-hide"
      disabled={isRunning}
      onclick={onFork}
      aria-label="Fork current thread"
      title="Fork thread"
    >
      <Icon name="git-fork" size={15} />
    </button>
  {/if}

  <button
    type="button"
    class="palette-trigger"
    onclick={onOpenPalette}
    aria-label={touchOnly ? 'Open command palette' : '⌘K Open command palette'}
    title={touchOnly ? 'Command palette' : 'Command palette (⌘K)'}
  >
    <Icon name="search" size={14} />
    {#if !touchOnly}
      <span class="kbd-hint desktop-only">⌘K</span>
    {/if}
  </button>

  {#if sidebarCollapsed || authRequired}
    <button
      type="button"
      class="icon-btn"
      class:desktop-only={!authRequired}
      onclick={onOpenSettings}
      aria-label={authRequired ? 'Sign in with token' : 'Settings'}
      title={touchOnly ? 'Settings' : 'Settings (⌘,)'}
    >
      <Icon name={authRequired ? 'key-round' : 'settings'} size={15} />
    </button>
  {/if}
</div>

<style>
  .badge-anchor {
    position: relative;
  }

  .scratch-chip {
    font-size: var(--text-2xs);
    font-weight: 600;
    padding: 0.1rem 0.5rem;
    border-radius: var(--r-full);
    background: var(--warning-surface);
    color: var(--warn-text);
    flex-shrink: 0;
  }

  .header-right {
    display: flex;
    align-items: center;
    gap: 2px;
    flex-shrink: 0;
  }

  .canvas-trigger {
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
    block-size: max(var(--h-control-sm), var(--target-size));
    padding-inline: var(--sp-2);
    border-radius: var(--r-sm);
    border: 1px solid var(--border-faint);
    background: var(--surface);
    color: var(--text-muted);
    font-size: var(--text-xs);
    font-weight: 500;
    white-space: nowrap;
    flex-shrink: 0;
    cursor: pointer;
    transition: color var(--dur-1), border-color var(--dur-1), background var(--dur-1);
  }

  .canvas-trigger[data-active='true'] {
    color: var(--text);
    border-color: var(--accent);
    background: color-mix(in srgb, var(--accent) 10%, var(--surface));
  }

  @media (hover: hover) {
    .canvas-trigger:hover {
      color: var(--text);
      border-color: var(--accent);
      background: color-mix(in srgb, var(--accent) 10%, var(--surface));
    }
  }

  .canvas-trigger:active {
    background: var(--wash-press);
    color: var(--text);
  }

  .stage-switcher {
    display: inline-flex;
    align-items: center;
    padding: 2px;
    border-radius: var(--r-md);
    border: 1px solid var(--border-faint);
    background: var(--surface);
    gap: 2px;
  }

  .stage-tab-btn {
    position: relative;
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    padding: 0.18rem 0.55rem;
    border: none;
    border-radius: calc(var(--r-md) - 2px);
    background: transparent;
    color: var(--text-muted);
    font-size: var(--text-xs);
    font-weight: 500;
    cursor: pointer;
  }

  .stage-tab-btn:active {
    background: var(--wash-press);
    color: var(--text);
  }

  .stage-tab-btn[data-active='true'] {
    background: var(--wash-hover);
    color: var(--text);
    font-weight: 600;
  }

  .stage-tab-count {
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .stage-unread-dot {
    inline-size: 6px;
    block-size: 6px;
    border-radius: var(--r-full);
    background: var(--accent);
  }

  .files-trigger {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    block-size: max(var(--h-control-sm), var(--target-size));
    padding-inline: var(--sp-2);
    border-radius: var(--r-sm);
    border: 1px solid transparent;
    background: transparent;
    color: var(--text-muted);
    font-size: var(--text-2xs);
    font-family: var(--font-mono);
    flex-shrink: 0;
    cursor: pointer;
  }

  .files-trigger[data-active='true'] {
    background: var(--wash-hover);
    color: var(--text);
  }

  @media (hover: hover) {
    .files-trigger:hover {
      background: var(--wash-hover);
      color: var(--text);
    }
  }

  .files-trigger:active {
    background: var(--wash-press);
    color: var(--text);
  }

  .palette-trigger {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: var(--sp-1h);
    block-size: max(var(--h-control-sm), var(--target-size));
    padding-inline: var(--sp-2);
    border-radius: var(--r-sm);
    border: 1px solid transparent;
    background: transparent;
    color: var(--icon-muted);
    flex-shrink: 0;
    cursor: pointer;
    transition:
      background-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  @media (hover: hover) {
    .palette-trigger:hover {
      background: var(--wash-hover);
      color: var(--text);
    }
  }

  .palette-trigger:active {
    background: var(--wash-press);
    color: var(--text);
  }

  @media (hover: none) and (pointer: coarse) {
    .palette-trigger .kbd-hint {
      display: none;
    }
  }

  @media (pointer: coarse) {
    .header-right :global(.icon-btn) {
      inline-size: var(--target-size);
      block-size: var(--target-size);
      min-inline-size: var(--target-size);
      min-block-size: var(--target-size);
    }

    .stage-tab-btn {
      min-block-size: var(--target-size);
      min-inline-size: var(--target-size);
    }
  }

  @container workspace (inline-size < 34rem) {

    .header-right {
      gap: var(--sp-1);
    }

    /* When workspace-column is narrow (e.g. desktop/iPad Canvas split), hide viewport-gated
     * desktop branch/scratch chips and the ⌘K pill so nothing duplicates or collides. */
    .scratch-chip,
    .palette-trigger .kbd-hint {
      display: none;
    }

    .compact-hide {
      display: none;
    }

    .stage-tab-btn {
      padding: 0.16rem 0.45rem;
      font-size: 0.72rem;
      min-block-size: max(1.85rem, var(--target-size));
      min-inline-size: var(--target-size);
    }

    .canvas-trigger,
    .files-trigger {
      min-block-size: max(2.25rem, var(--target-size));
      block-size: max(2.25rem, var(--target-size));
    }

    .palette-trigger,
    .header-right :global(.icon-btn) {
      min-inline-size: max(2.25rem, var(--target-size));
      min-block-size: max(2.25rem, var(--target-size));
      inline-size: max(2.25rem, var(--target-size));
      block-size: max(2.25rem, var(--target-size));
      padding-inline: 0;
    }
  }
</style>
