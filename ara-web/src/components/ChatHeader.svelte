<script lang="ts">
  import { TOUCH_ONLY_MEDIA_QUERY, isTouchOnly, watchMedia } from '../lib/sheet';
  import { makeMonogram } from '../lib/format';
  import ChatBreadcrumb from './ChatBreadcrumb.svelte';
  import ChatHeaderActions from './ChatHeaderActions.svelte';
  import Icon from './Icon.svelte';
  import type { TurnNavigation } from '../lib/transcriptTurns';

  interface Props {
    navigation?: TurnNavigation;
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
    navigation,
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

    <ChatBreadcrumb {hasMessages} {navigation} {monogram} {title} {workspaceName} {workspaceColor} {isScratch} {projectMode} {gitBranch} {worktreePath} {isRunning} {connectionState} {onIsolateWorktree} />
  </div>

  <ChatHeaderActions
    {touchOnly}
    {projectMode}
    {agentName}
    {contextCount}
    {contextOpen}
    {onToggleContext}
    {sidebarCollapsed}
    {changedFileCount}
    {filesDrawerOpen}
    {canvasTileCount}
    {canvasUnreadCount}
    {stageOpen}
    {stageMode}
    {stageMobileTab}
    {hasMessages}
    {hasWorkGroups}
    {allWorkExpanded}
    {isRunning}
    {authRequired}
    {onOpenPalette}
    {onFork}
    {onToggleFilesDrawer}
    {onToggleStage}
    {onSelectStageTab}
    {onToggleAllWork}
    {onOpenSettings}
  />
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

  @media (pointer: coarse) {
    .header-left :global(.icon-btn) {
      inline-size: var(--target-size);
      block-size: var(--target-size);
      min-inline-size: var(--target-size);
      min-block-size: var(--target-size);
    }
  }

  @container workspace (inline-size < 34rem) {
    .header-left {
      gap: var(--sp-2);
    }

    /* When workspace-column is narrow (e.g. desktop/iPad Canvas split), hide viewport-gated
     * desktop branch/scratch chips and the ⌘K pill so nothing duplicates or collides. */

    .header-left :global(.icon-btn) {
      min-inline-size: max(2.25rem, var(--target-size));
      min-block-size: max(2.25rem, var(--target-size));
      inline-size: max(2.25rem, var(--target-size));
      block-size: max(2.25rem, var(--target-size));
      padding-inline: 0;
    }
  }
</style>
