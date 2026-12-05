<script lang="ts">
  import { TOUCH_ONLY_MEDIA_QUERY, isTouchOnly, watchMedia } from '../lib/sheet';
  import { makeMonogram } from '../lib/timeline';
  import Icon from './Icon.svelte';

  interface Props {
    title: string;
    workspaceName: string;
    workspaceColor?: string | null;
    isScratch?: boolean;
    projectMode?: 'code' | 'chat';
    agentName?: string;
    contextCount?: number;
    contextOpen?: boolean;
    onToggleContext?: () => void;
    gitBranch: string | null;
    worktreePath?: string | null;
    sidebarCollapsed: boolean;
    attentionCount?: number;
    unreadCount?: number;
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
    workspaceColor = null,
    isScratch = false,
    projectMode = 'code',
    agentName,
    contextCount = 0,
    contextOpen = false,
    onToggleContext,
    gitBranch,
    worktreePath = null,
    sidebarCollapsed,
    attentionCount = 0,
    unreadCount = 0,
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

  let touchOnly = $state(isTouchOnly());

  $effect(() =>
    watchMedia(TOUCH_ONLY_MEDIA_QUERY, (matches) => {
      touchOnly = matches;
    }),
  );

  const activityText = $derived(
    attentionCount > 0
      ? `${attentionCount} awaiting input`
      : unreadCount > 0
        ? `${unreadCount} unread`
        : runningCount > 0
          ? `${runningCount} running`
          : '',
  );
  const activityLabel = $derived(activityText ? `, ${activityText}` : '');
  const monogram = $derived(isScratch ? '✦' : makeMonogram(workspaceName));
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

<header class="topbar" data-chat-header="">
  <div class="header-left">
    <button
      type="button"
      class="icon-btn mobile-only badge-anchor"
      onclick={onOpenMobileDrawer}
      aria-label={`Open projects and threads${activityLabel}`}
      title={activityText ? `Projects & threads (${activityText})` : 'Projects & threads'}
    >
      <Icon name="panel-left" size={17} />
      {#if attentionCount > 0}
        <span class="btn-badge attention">{attentionCount}</span>
      {:else if unreadCount > 0}
        <span class="btn-badge unread">{unreadCount}</span>
      {:else if runningCount > 0}
        <span class="btn-badge running">{runningCount}</span>
      {/if}
    </button>

    {#if sidebarCollapsed}
      <button
        type="button"
        class="expand-sidebar-btn desktop-only badge-anchor"
        onclick={onToggleDesktopSidebar}
        aria-label={`${monogram}${activityText ? ` ${activityText}` : ''}, Expand sidebar`}
        title={touchOnly
          ? activityText
            ? `Expand sidebar (${activityText})`
            : 'Expand sidebar'
          : activityText
            ? `Expand sidebar (${activityText}, ⌘B)`
            : 'Expand sidebar (⌘B)'}
      >
        <span class="mini-monogram" aria-hidden="true">{monogram}</span>
        <Icon name="panel-left" size={14} />
        {#if attentionCount > 0}
          <span class="btn-badge attention">{attentionCount}</span>
        {:else if unreadCount > 0}
          <span class="btn-badge unread">{unreadCount}</span>
        {:else if runningCount > 0}
          <span class="btn-badge running">{runningCount}</span>
        {/if}
      </button>
    {/if}

    <div class="title-cluster">
      <span class="status-dot mobile-dot" data-state={connectionState} aria-hidden="true"></span>
      <nav class="header-breadcrumb" aria-label="Breadcrumb">
        <ol class="breadcrumb-list">
          {#if isScratch || workspaceName}
            <li class="crumb-workspace">
              <span
                class="crumb-monogram"
                data-color={workspaceColor ?? undefined}
                aria-hidden="true"
              >
                {monogram}
              </span>
              <span class="crumb-workspace-name">{isScratch ? 'Chats' : workspaceName}</span>
            </li>
          {/if}
          <li class="crumb-current" aria-current="page">
            <div class="title-stack">
              <h1 class="thread-title">{title}</h1>
              {#if isScratch}
                <span class="mobile-subtitle">Chats</span>
              {:else if workspaceName}
                <span class="mobile-subtitle">{projectMode === 'code' && gitBranch ? `${workspaceName} · ${gitBranch}` : workspaceName}</span>
              {/if}
            </div>
          </li>
        </ol>
      </nav>
      {#if !isScratch && projectMode === 'code' && gitBranch}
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
</header>

<style>
  .header-left {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    min-inline-size: 0;
    min-block-size: var(--h-control-sm);
    flex: 1;
  }

  .badge-anchor {
    position: relative;
  }

  .btn-badge {
    position: absolute;
    inset-block-start: -3px;
    inset-inline-end: -3px;
    min-inline-size: 1rem;
    block-size: 1rem;
    padding-inline: 0.25rem;
    border-radius: var(--r-full);
    box-shadow: 0 0 0 2px var(--canvas);
    pointer-events: none;
    font-family: var(--font-mono);
    font-size: 0.62rem;
    font-weight: 700;
    display: grid;
    place-items: center;
    line-height: 1;
  }

  .mobile-only.badge-anchor .btn-badge {
    inset-block-start: 2px;
    inset-inline-end: 2px;
  }

  .btn-badge.attention {
    background: var(--warning-surface);
    color: var(--warn-text);
  }

  .btn-badge.unread {
    background: var(--ok);
    color: var(--canvas);
  }

  .btn-badge.running {
    background: var(--accent);
    color: var(--accent-ink);
  }

  .expand-sidebar-btn {
    align-items: center;
    gap: var(--sp-1h);
    block-size: max(var(--h-control-sm), var(--target-size));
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

  @media (hover: hover) {
    .expand-sidebar-btn:hover {
      background: var(--wash-hover);
      color: var(--text);
    }
  }

  .expand-sidebar-btn:active {
    background: var(--wash-press);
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

  @media (min-width: 56rem) and (max-width: 59.999rem) {
    :global(.app-shell[data-stage-open='false']) .mobile-dot {
      display: none;
    }
  }

  .header-breadcrumb {
    min-inline-size: 0;
    flex: 1;
    overflow: hidden;
  }

  .breadcrumb-list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    min-inline-size: 0;
  }

  .crumb-workspace {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1h);
    min-inline-size: 0;
    max-inline-size: 11rem;
    flex-shrink: 1;
    color: var(--text-muted);
    font-size: var(--text-xs);
    font-weight: 500;
  }

  .crumb-monogram {
    inline-size: 1.15rem;
    block-size: 1.15rem;
    border-radius: var(--r-xs);
    background: var(--accent-surface);
    color: var(--accent-text);
    border: 1px solid color-mix(in oklab, currentColor 22%, transparent);
    display: grid;
    place-items: center;
    font-size: 0.58rem;
    font-weight: 700;
    letter-spacing: -0.02em;
    flex-shrink: 0;
  }

  .crumb-monogram[data-color='blue'] {
    background: color-mix(in oklab, light-dark(#2563eb, #60a5fa) 16%, transparent);
    color: light-dark(#1d4ed8, #93c5fd);
  }
  .crumb-monogram[data-color='amber'] {
    background: color-mix(in oklab, light-dark(#d97706, #fbbf24) 16%, transparent);
    color: light-dark(#b45309, #fcd34d);
  }
  .crumb-monogram[data-color='emerald'] {
    background: color-mix(in oklab, light-dark(#059669, #34d399) 16%, transparent);
    color: light-dark(#047857, #6ee7b7);
  }
  .crumb-monogram[data-color='violet'] {
    background: color-mix(in oklab, light-dark(#7c3aed, #a78bfa) 16%, transparent);
    color: light-dark(#6d28d9, #c4b5fd);
  }
  .crumb-monogram[data-color='rose'] {
    background: color-mix(in oklab, light-dark(#e11d48, #fb7185) 16%, transparent);
    color: light-dark(#be123c, #fda4af);
  }
  .crumb-monogram[data-color='cyan'] {
    background: color-mix(in oklab, light-dark(#0891b2, #22d3ee) 16%, transparent);
    color: light-dark(#0e7490, #67e8f9);
  }
  .crumb-monogram[data-color='orange'] {
    background: color-mix(in oklab, light-dark(#ea580c, #fb923c) 16%, transparent);
    color: light-dark(#c2410c, #fdba74);
  }
  .crumb-monogram[data-color='indigo'] {
    background: color-mix(in oklab, light-dark(#4f46e5, #818cf8) 16%, transparent);
    color: light-dark(#4338ca, #a5b4fc);
  }

  .crumb-workspace-name {
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .crumb-current {
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    min-inline-size: 0;
    flex: 1;
  }

  .crumb-workspace + .crumb-current::before {
    content: '/' / '';
    color: var(--text-faint);
    font-size: var(--text-xs);
    flex-shrink: 0;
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
    position: relative;
    align-items: center;
    gap: 4px;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text-muted);
    min-block-size: 1.6rem;
    block-size: 1.6rem;
    padding: 0 0.5rem;
    border: 1px solid transparent;
    border-radius: var(--r-full);
    background: var(--wash-hover);
    flex-shrink: 0;
    cursor: pointer;
  }

  @media (pointer: coarse) {
    .branch-chip::after {
      content: '';
      position: absolute;
      inset-block: -9px;
      inset-inline: -4px;
    }
  }

  @media (hover: hover) {
    .branch-chip:not(:disabled):hover {
      border-color: var(--border);
      color: var(--text);
    }
  }

  .branch-chip:not(:disabled):active {
    background: var(--wash-press);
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
    .header-left :global(.icon-btn),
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
    .header-left {
      gap: var(--sp-2);
    }

    .title-cluster {
      gap: var(--sp-2);
    }

    .header-right {
      gap: var(--sp-1);
    }

    .mobile-subtitle {
      display: block;
    }

    .crumb-workspace {
      display: none;
    }

    .crumb-workspace + .crumb-current::before {
      content: none;
    }

    /* When workspace-column is narrow (e.g. desktop/iPad Canvas split), hide viewport-gated
     * desktop branch/scratch chips and the ⌘K pill so nothing duplicates or collides. */
    .branch-chip,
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
    .header-left :global(.icon-btn),
    .header-right :global(.icon-btn) {
      min-inline-size: max(2.25rem, var(--target-size));
      min-block-size: max(2.25rem, var(--target-size));
      inline-size: max(2.25rem, var(--target-size));
      block-size: max(2.25rem, var(--target-size));
      padding-inline: 0;
    }
  }
</style>
