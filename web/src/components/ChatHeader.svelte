<script lang="ts">
  import { makeMonogram } from '../lib/timeline';
  import Icon from './Icon.svelte';

  interface Props {
    title: string;
    workspaceName: string;
    gitBranch: string | null;
    sidebarCollapsed: boolean;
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
    onToggleAllWork: () => void;
    onOpenSettings: () => void;
  }

  let {
    title,
    workspaceName,
    gitBranch,
    sidebarCollapsed,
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
    onToggleAllWork,
    onOpenSettings,
  }: Props = $props();

  const monogram = $derived(makeMonogram(workspaceName));
</script>

<header class="topbar" data-chat-header="">
  <div class="header-left">
    <button
      type="button"
      class="icon-btn mobile-only"
      onclick={onOpenMobileDrawer}
      aria-label="Open sessions"
      title="Sessions"
    >
      <Icon name="panel-left" size={17} />
    </button>

    {#if sidebarCollapsed}
      <button
        type="button"
        class="expand-sidebar-btn desktop-only"
        onclick={onToggleDesktopSidebar}
        aria-label="Expand sidebar"
        title="Expand sidebar (⌘B)"
      >
        <span class="mini-monogram" aria-hidden="true">{monogram}</span>
        <Icon name="panel-left" size={14} />
      </button>
    {/if}

    <div class="title-cluster">
      <span class="status-dot mobile-dot" data-state={connectionState} aria-hidden="true"></span>
      <h1 class="thread-title">{title}</h1>
      {#if gitBranch && sidebarCollapsed}
        <span class="branch-chip desktop-only">
          <Icon name="git-branch" size={12} />
          <span>{gitBranch}</span>
        </span>
      {/if}
    </div>
  </div>

  <div class="header-right">
    {#if hasWorkGroups}
      <button
        type="button"
        class="icon-btn"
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
        class="icon-btn"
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
      aria-label="Open command palette"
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

  .thread-title {
    flex: 1;
    min-inline-size: 0;
    font-size: var(--text-sm);
    font-weight: 500;
    color: var(--text);
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .branch-chip {
    align-items: center;
    gap: 4px;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text-muted);
    padding: 0.12rem 0.45rem;
    border-radius: var(--r-full);
    background: var(--wash-hover);
    flex-shrink: 0;
  }

  .header-right {
    display: flex;
    align-items: center;
    gap: 2px;
    flex-shrink: 0;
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
</style>
