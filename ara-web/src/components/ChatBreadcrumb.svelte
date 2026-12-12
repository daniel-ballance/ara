<script lang="ts">
  import PromptNavigator from './PromptNavigator.svelte';
  import Icon from './Icon.svelte';
  import type { TurnNavigation } from '../lib/transcriptTurns';

  interface Props {
    navigation?: TurnNavigation;
    title: string;
    hasMessages: boolean;
    workspaceName: string;
    workspaceColor: string | null;
    isScratch: boolean;
    projectMode: 'code' | 'chat';
    gitBranch: string | null;
    worktreePath: string | null;
    isRunning: boolean;
    connectionState: 'connected' | 'running' | 'error' | 'idle';
    onIsolateWorktree?: () => void;
    monogram: string;
  }

  let {
    navigation, hasMessages, title, workspaceName, workspaceColor, isScratch, projectMode, gitBranch, worktreePath, isRunning, connectionState, onIsolateWorktree, monogram,
  }: Props = $props();
</script>

<div class="title-cluster">
  {#if connectionState === 'error' || connectionState === 'running'}
    <span class="status-dot mobile-dot" data-state={connectionState} aria-hidden="true"></span>
  {/if}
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
          {#if navigation}
            <PromptNavigator {title} {navigation} />
          {:else}
            <h1 class="thread-title">
              {#if !hasMessages && workspaceName && !isScratch}
                <span class="wide-title">{title}</span>
                <span class="compact-title">{workspaceName}</span>
              {:else}
                {title}
              {/if}
            </h1>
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

<style>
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

  .title-stack :global(.thread-title) {
    min-inline-size: 0;
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text);
    line-height: 1.25;
  }

  .thread-title {
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .compact-title { display: none; }

  .branch-chip > span:first-of-type {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .branch-chip {
    max-inline-size: 35%;
    min-inline-size: 0;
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

  @container workspace (inline-size < 40rem) {

    .title-cluster {
      gap: var(--sp-2);
    }

    .compact-title { display: inline; }
    .wide-title { display: none; }
    .title-stack :global(.thread-title) { font-size: var(--text-md); }

    .crumb-workspace {
      display: none;
    }

    .crumb-workspace + .crumb-current::before {
      content: none;
    }

    /* When workspace-column is narrow (e.g. desktop/iPad Canvas split), hide viewport-gated
     * desktop branch/scratch chips and the ⌘K pill so nothing duplicates or collides. */
    .branch-chip {
      display: none;
    }
  }
</style>
