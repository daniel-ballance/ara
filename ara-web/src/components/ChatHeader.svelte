<script lang="ts">
  import { makeMonogram } from '../lib/timeline';
  import Icon from './Icon.svelte';

  interface Props {
    title: string;
    workspaceName: string;
    isScratch?: boolean;
    gitBranch: string | null;
    worktreePath?: string | null;
    sidebarCollapsed: boolean;
    attentionCount?: number;
    runningCount?: number;
    changedFileCount?: number;
    filesDrawerOpen?: boolean;
    canvasTileCount?: number;
    canvasUnreadCount?: number;
    stageOpen?: boolean;
    stageMode?: 'split' | 'tabs';
    stageMobileTab?: 'chat' | 'canvas';
    hasMessages: boolean;
    hasWorkGroups: boolean;
    allWorkExpanded: boolean;
    isRunning: boolean;
    authRequired: boolean;
    connectionState: 'connected' | 'running' | 'error' | 'idle';
    onOpenMobileDrawer: () => void;
    onToggleDesktopSidebar: () => void;
    onOpenPalette: () => void;
    onFork: () => void;
    onToggleFilesDrawer?: () => void;
    onToggleStage?: () => void;
    onSelectStageTab?: (tab: 'chat' | 'canvas') => void;
    onIsolateWorktree?: () => void;
    onToggleAllWork: () => void;
    onOpenSettings: () => void;
  }

  let {
    title,
    workspaceName,
    isScratch = false,
    gitBranch,
    worktreePath = null,
    sidebarCollapsed,
    attentionCount = 0,
    runningCount = 0,
    changedFileCount = 0,
    filesDrawerOpen = false,
    canvasTileCount = 0,
    canvasUnreadCount = 0,
    stageOpen = false,
    stageMode = 'split',
    stageMobileTab = 'chat',
    hasMessages,
    hasWorkGroups,
    allWorkExpanded,
    isRunning,
    authRequired,
    connectionState,
    onOpenMobileDrawer,
    onToggleDesktopSidebar,
    onOpenPalette,
    onFork,
    onToggleFilesDrawer,
    onToggleStage,
    onSelectStageTab,
    onIsolateWorktree,
    onToggleAllWork,
    onOpenSettings,
  }: Props = $props();

  const activityLabel = $derived(attentionCount > 0 ? `, ${attentionCount} awaiting input`
    : runningCount > 0 ? `, ${runningCount} running` : '');
  const monogram = $derived(isScratch ? '✦' : makeMonogram(workspaceName));
</script>

<header class="topbar" data-chat-header="">
  <div class="header-left">
    <button
      type="button"
      class="icon-btn mobile-only badge-anchor"
      onclick={onOpenMobileDrawer}
      aria-label={`Open projects and threads${activityLabel}`}
      title="Projects & threads"
    >
      <Icon name="panel-left" size={17} />
      {#if attentionCount > 0}
        <span class="btn-badge attention">{attentionCount}</span>
      {:else if runningCount > 0}
        <span class="btn-badge running">{runningCount}</span>
      {/if}
    </button>

    {#if sidebarCollapsed}
      <button
        type="button"
        class="expand-sidebar-btn desktop-only badge-anchor"
        onclick={onToggleDesktopSidebar}
        aria-label={`${monogram}${attentionCount > 0 ? ` ${attentionCount} awaiting input` : ''}, Expand sidebar`}
        title="Expand sidebar (⌘B)"
      >
        <span class="mini-monogram" aria-hidden="true">{monogram}</span>
        <Icon name="panel-left" size={14} />
        {#if attentionCount > 0}
          <span class="btn-badge attention">{attentionCount}</span>
        {/if}
      </button>
    {/if}

    <div class="title-cluster">
      <span class="status-dot mobile-dot" data-state={connectionState} aria-hidden="true"></span>
      <div class="title-stack">
        <h1 class="thread-title">{title}</h1>
        {#if isScratch}
          <span class="mobile-subtitle">Scratch</span>
        {:else if workspaceName}
          <span class="mobile-subtitle">{gitBranch ? `${workspaceName} · ${gitBranch}` : workspaceName}</span>
        {/if}
      </div>
      {#if isScratch}
        <span class="scratch-chip desktop-only">Scratch</span>
      {:else if gitBranch}
        <button
          type="button"
          class="branch-chip desktop-only"
          data-worktree={Boolean(worktreePath)}
          disabled={isRunning || Boolean(worktreePath) || !onIsolateWorktree}
          onclick={() => onIsolateWorktree?.()}
          title={worktreePath
            ? `Isolated git worktree: ${worktreePath}`
            : `Branch ${gitBranch} — click to isolate this thread in its own git worktree`}
        >
          <Icon name="git-branch" size={12} />
          <span>{gitBranch}</span>
          {#if worktreePath}
            <span class="wt-tag">wt</span>
          {/if}
        </button>
      {/if}
    </div>
  </div>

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
              <span class="stage-unread-dot" aria-label="{canvasUnreadCount} unread Canvas updates"></span>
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
          aria-label="Toggle Canvas ({canvasTileCount} tiles)"
          title={stageOpen ? 'Hide Canvas' : `Show Canvas (${canvasTileCount})`}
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

    {#if onToggleFilesDrawer && (changedFileCount > 0 || filesDrawerOpen)}
      <button
        type="button"
        class="files-trigger"
        data-active={filesDrawerOpen}
        onclick={onToggleFilesDrawer}
        aria-label={`${changedFileCount} changed files, toggle drawer`}
        title="Changed files ({changedFileCount})"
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
        title={allWorkExpanded ? 'Collapse all work (⌘.)' : 'Expand all work (⌘.)'}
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
      aria-label="⌘K Open command palette"
      title="Command palette (⌘K)"
    >
      <Icon name="search" size={14} />
      <span class="kbd-hint desktop-only">⌘K</span>
    </button>

    {#if sidebarCollapsed || authRequired}
      <button
        type="button"
        class="icon-btn"
        class:desktop-only={!authRequired}
        onclick={onOpenSettings}
        aria-label={authRequired ? 'Sign in with token' : 'Settings'}
        title="Settings (⌘,)"
      >
        <Icon name={authRequired ? 'key-round' : 'settings'} size={15} />
      </button>
    {/if}
  </div>
</header>

<style>
  .header-left {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    min-inline-size: 0;
    flex: 1;
  }

  .badge-anchor {
    position: relative;
  }

  .btn-badge {
    position: absolute;
    inset-block-start: 0;
    inset-inline-end: -4px;
    min-inline-size: 1rem;
    block-size: 1rem;
    padding-inline: 0.25rem;
    border-radius: var(--r-full);
    font-family: var(--font-mono);
    font-size: 0.62rem;
    font-weight: 700;
    display: grid;
    place-items: center;
    line-height: 1;
  }

  .btn-badge.attention {
    background: var(--warning-surface);
    color: var(--warn-text);
  }

  .btn-badge.running {
    background: var(--accent);
    color: var(--accent-ink);
  }

  .expand-sidebar-btn {
    align-items: center;
    gap: var(--sp-1h);
    block-size: var(--h-control-sm);
    padding-inline: var(--sp-1) var(--sp-2);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface);
    color: var(--text-muted);
    cursor: pointer;
    flex-shrink: 0;
    transition:
      background-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  .expand-sidebar-btn:hover {
    background: var(--wash-hover);
    color: var(--text);
  }

  .mini-monogram {
    inline-size: 1.25rem;
    block-size: 1.25rem;
    border-radius: var(--r-xs);
    background: var(--accent-surface);
    color: var(--accent-text);
    display: grid;
    place-items: center;
    font-size: 0.625rem;
    font-weight: 600;
  }

  .title-cluster {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    flex: 1;
    min-inline-size: 0;
    overflow: hidden;
  }

  .mobile-dot {
    display: inline-block;
    flex-shrink: 0;
  }

  @media (min-width: 60rem) {
    .mobile-dot {
      display: none;
    }
  }

  .title-stack {
    display: flex;
    flex-direction: column;
    min-inline-size: 0;
    flex: 1;
  }

  .thread-title {
    min-inline-size: 0;
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text);
    line-height: 1.25;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .mobile-subtitle {
    display: none;
    min-inline-size: 0;
    font-size: 0.68rem;
    line-height: 1.15;
    color: var(--text-muted);
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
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

  .branch-chip {
    align-items: center;
    gap: 4px;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text-muted);
    padding: 0.12rem 0.5rem;
    border: 1px solid transparent;
    border-radius: var(--r-full);
    background: var(--wash-hover);
    flex-shrink: 0;
    cursor: pointer;
  }

  .branch-chip:not(:disabled):hover {
    border-color: var(--border);
    color: var(--text);
  }

  .branch-chip[data-worktree='true'] {
    background: var(--accent-surface);
    color: var(--accent-text);
    border-color: var(--accent-border);
  }

  .wt-tag {
    font-size: 0.6rem;
    text-transform: uppercase;
    opacity: 0.85;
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
    block-size: var(--h-control-sm);
    padding-inline: var(--sp-2);
    border-radius: var(--r-sm);
    border: 1px solid var(--border-faint);
    background: var(--surface);
    color: var(--text-muted);
    font-size: var(--text-xs);
    font-weight: 500;
    cursor: pointer;
    transition: color var(--dur-1), border-color var(--dur-1), background var(--dur-1);
  }

  .canvas-trigger:hover,
  .canvas-trigger[data-active='true'] {
    color: var(--text);
    border-color: var(--accent);
    background: color-mix(in srgb, var(--accent) 10%, var(--surface));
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
    block-size: var(--h-control-sm);
    padding-inline: var(--sp-2);
    border-radius: var(--r-sm);
    border: 1px solid transparent;
    background: transparent;
    color: var(--text-muted);
    font-size: var(--text-2xs);
    font-family: var(--font-mono);
    cursor: pointer;
  }

  .files-trigger:hover,
  .files-trigger[data-active='true'] {
    background: var(--wash-hover);
    color: var(--text);
  }

  .palette-trigger {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: var(--sp-1h);
    block-size: var(--h-control-sm);
    padding-inline: var(--sp-2);
    border-radius: var(--r-sm);
    border: 1px solid transparent;
    background: transparent;
    color: var(--icon-muted);
    cursor: pointer;
    transition:
      background-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  .palette-trigger:hover {
    background: var(--wash-hover);
    color: var(--text);
  }

  @container workspace (inline-size < 34rem) {
    .header-left {
      gap: var(--sp-1h);
    }

    .title-cluster {
      gap: var(--sp-1h);
    }

    .mobile-subtitle {
      display: block;
    }

    .compact-hide {
      display: none;
    }

    .stage-tab-btn {
      padding: 0.16rem 0.45rem;
      font-size: 0.72rem;
      min-block-size: 1.85rem;
      min-inline-size: 0;
    }

    .palette-trigger,
    .header-left :global(.icon-btn),
    .header-right :global(.icon-btn) {
      min-inline-size: 2.15rem;
      min-block-size: 2.15rem;
      inline-size: 2.15rem;
      block-size: 2.15rem;
      padding-inline: 0;
    }
  }
</style>
