<script lang="ts">
  import { formatRelativeTime, groupSessionsByRecency, makeMonogram } from '../lib/timeline';
  import type { SessionSummary } from '../lib/types';
  import Icon from './Icon.svelte';

  interface Props {
    sessions: SessionSummary[];
    activeThreadId: string;
    isRunning: boolean;
    loading: boolean;
    disabled?: boolean;
    workspaceName: string;
    gitBranch: string | null;
    agentName: string | null;
    authRequired: boolean;
    connectionState: 'connected' | 'running' | 'error' | 'idle';
    idPrefix: string;
    onNew: () => void;
    onSelect: (sessionId: string) => void;
    onDelete: (sessionId: string) => void;
    onSearch: (query: string) => void;
    onOpenSettings: () => void;
    onCollapse?: () => void;
    onClose?: () => void;
  }

  let {
    sessions,
    activeThreadId,
    isRunning,
    loading,
    disabled = false,
    workspaceName,
    gitBranch,
    agentName,
    authRequired,
    connectionState,
    idPrefix,
    onNew,
    onSelect,
    onDelete,
    onSearch,
    onOpenSettings,
    onCollapse,
    onClose,
  }: Props = $props();

  let searchQuery = $state('');
  let confirmingDeleteId = $state<string | null>(null);

  const grouped = $derived(groupSessionsByRecency(sessions));
  const monogram = $derived(makeMonogram(workspaceName));

  function handleSearchSubmit(event: SubmitEvent) {
    event.preventDefault();
    onSearch(searchQuery);
  }

  function requestDelete(sessionId: string) {
    if (confirmingDeleteId === sessionId) {
      confirmingDeleteId = null;
      onDelete(sessionId);
    } else {
      confirmingDeleteId = sessionId;
    }
  }
</script>

<div class="sidebar-panel" data-slot="sidebar-inner">
  <div class="sidebar-header">
    <div class="workspace-id">
      <span class="project-monogram" data-slot="project-monogram" aria-hidden="true">
        {monogram}
      </span>
      <div class="workspace-meta">
        <div class="workspace-name-row">
          <span class="workspace-name">{workspaceName}</span>
          <span class="status-dot" data-state={connectionState} aria-hidden="true"></span>
        </div>
        {#if gitBranch || agentName}
          <div class="workspace-sub">
            {#if gitBranch}
              <span class="branch-inline">
                <Icon name="git-branch" size={11} />
                <span>{gitBranch}</span>
              </span>
            {/if}
            {#if agentName}
              <span class="agent-inline">{agentName}</span>
            {/if}
          </div>
        {/if}
      </div>
    </div>

    <div class="sidebar-header-actions">
      <button
        type="button"
        class="icon-btn"
        onclick={onNew}
        aria-label="New session"
        title="New session (⌘⇧O)"
      >
        <Icon name="square-pen" size={15} />
      </button>
      {#if onCollapse}
        <button
          type="button"
          class="icon-btn"
          onclick={onCollapse}
          aria-label="Collapse sidebar"
          title="Collapse sidebar (⌘B)"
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

  <search class="sidebar-search">
    <form class="search-wrap" onsubmit={handleSearchSubmit}>
      <label for="{idPrefix}-session-search" class="visually-hidden">Filter sessions</label>
      <span class="search-icon" aria-hidden="true">
        <Icon name="search" size={14} />
      </span>
      <input
        id="{idPrefix}-session-search"
        type="search"
        class="search-input"
        bind:value={searchQuery}
        oninput={() => onSearch(searchQuery)}
        placeholder="Search sessions…"
      />
    </form>
  </search>

  <nav class="session-list" aria-label="Saved sessions">
    {#if loading && sessions.length === 0}
      <p class="empty-note">Loading sessions…</p>
    {:else if grouped.length === 0}
      <p class="empty-note">
        {searchQuery.trim() ? 'No matching sessions.' : 'No saved sessions yet.'}
      </p>
    {:else}
      {#each grouped as group (group.label)}
        <div class="session-group">
          <div class="group-label">{group.label}</div>
          <ul>
            {#each group.sessions as s (s.session_id)}
              {@const active = s.session_id === activeThreadId}
              {@const confirming = confirmingDeleteId === s.session_id}
              <li
                class="session-row"
                data-thread-item=""
                data-active={active}
                data-confirming={confirming}
                onmouseleave={() => {
                  if (confirmingDeleteId === s.session_id) confirmingDeleteId = null;
                }}
              >
                <button
                  type="button"
                  class="session-btn"
                  aria-current={active ? 'page' : undefined}
                  {disabled}
                  onclick={() => {
                    confirmingDeleteId = null;
                    onSelect(s.session_id);
                  }}
                >
                  {#if active && isRunning}
                    <span class="status-dot" data-state="running" aria-hidden="true"></span>
                  {/if}
                  <span class="session-title">{s.title || s.session_id.slice(0, 8)}</span>
                </button>

                {#if confirming}
                  <div class="confirm-actions">
                    <button
                      type="button"
                      class="confirm-del"
                      onclick={() => requestDelete(s.session_id)}
                      aria-label="Confirm delete session {s.title || s.session_id.slice(0, 8)}"
                    >
                      Delete
                    </button>
                    <button
                      type="button"
                      class="icon-btn"
                      onclick={() => {
                        confirmingDeleteId = null;
                      }}
                      aria-label="Cancel delete"
                    >
                      <Icon name="x" size={13} />
                    </button>
                  </div>
                {:else}
                  <span class="session-time">{formatRelativeTime(s.updated_at)}</span>
                  <button
                    type="button"
                    class="icon-btn delete-btn"
                    aria-label="Delete session {s.title || s.session_id.slice(0, 8)}"
                    title="Delete session"
                    onclick={() => requestDelete(s.session_id)}
                  >
                    <Icon name="trash-2" size={14} />
                  </button>
                {/if}
              </li>
            {/each}
          </ul>
        </div>
      {/each}
    {/if}
  </nav>

  <div class="sidebar-footer">
    <button
      type="button"
      class="footer-row"
      data-attention={authRequired}
      onclick={onOpenSettings}
    >
      <Icon name={authRequired ? 'key-round' : 'settings'} size={15} />
      <span>{authRequired ? 'Sign in with token' : 'Settings & themes'}</span>
    </button>
  </div>
</div>

<style>
  .sidebar-panel {
    display: flex;
    flex-direction: column;
    block-size: 100%;
    min-block-size: 0;
  }

  .sidebar-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    min-block-size: var(--h-topbar);
    padding: var(--sp-2) var(--sp-2) var(--sp-1) var(--sp-3);
  }

  .workspace-id {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    min-inline-size: 0;
    flex: 1;
  }

  .project-monogram {
    inline-size: 1.625rem;
    block-size: 1.625rem;
    border-radius: var(--r-sm);
    background: var(--accent-surface);
    color: var(--accent-text);
    border: 1px solid var(--accent-border);
    display: grid;
    place-items: center;
    font-size: var(--text-2xs);
    font-weight: 600;
    letter-spacing: 0.02em;
    flex-shrink: 0;
  }

  .workspace-meta {
    display: flex;
    flex-direction: column;
    min-inline-size: 0;
    gap: 1px;
  }

  .workspace-name-row {
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    min-inline-size: 0;
  }

  .workspace-name {
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .workspace-sub {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    font-size: var(--text-2xs);
    color: var(--text-muted);
    min-inline-size: 0;
  }

  .branch-inline {
    display: inline-flex;
    align-items: center;
    gap: 3px;
    font-family: var(--font-mono);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    min-inline-size: 0;
  }

  .agent-inline {
    flex-shrink: 0;
    color: var(--text-faint);
  }

  .sidebar-header-actions {
    display: flex;
    align-items: center;
    gap: 2px;
    flex-shrink: 0;
  }

  .sidebar-search {
    padding: var(--sp-1) var(--sp-2) var(--sp-2);
  }

  .search-wrap {
    position: relative;
    display: flex;
    align-items: center;
  }

  .search-icon {
    position: absolute;
    inset-inline-start: var(--sp-2);
    color: var(--icon-muted);
    pointer-events: none;
    display: grid;
    place-items: center;
  }

  .search-input {
    width: 100%;
    block-size: var(--h-control-sm);
    padding-inline: 1.85rem var(--sp-2);
    border-radius: var(--r-md);
    border: 1px solid transparent;
    background: var(--wash-hover);
    color: var(--text);
    font-size: var(--text-sm);
    outline: none;
    transition:
      background-color var(--dur-1) var(--ease-out),
      border-color var(--dur-1) var(--ease-out);
  }

  .search-input:focus {
    background: var(--surface);
    border-color: var(--ring);
  }

  .session-list {
    flex: 1;
    min-block-size: 0;
    overflow-y: auto;
    overscroll-behavior-y: contain;
    padding: 0 var(--sp-2) var(--sp-2);
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
  }

  .session-group {
    display: flex;
    flex-direction: column;
    gap: 2px;
  }

  .group-label {
    font-size: var(--text-2xs);
    font-weight: 500;
    color: var(--text-muted);
    padding: var(--sp-1) var(--sp-2) var(--sp-0h);
  }

  .session-group ul {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 1px;
  }

  .session-row {
    position: relative;
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    gap: var(--sp-1h);
    min-block-size: var(--h-row);
    padding-inline: var(--sp-2) var(--sp-1);
    border-radius: var(--r-md);
    color: var(--text-muted);
    transition:
      background-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  .session-row:hover {
    background: var(--sidebar-row-hover);
    color: var(--text);
  }

  .session-row:has(.session-btn:active) {
    background: var(--sidebar-row-active);
  }

  .session-row[data-active='true'] {
    background: var(--sidebar-row-selected);
    color: var(--text);
  }

  .session-btn {
    all: unset;
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    min-inline-size: 0;
    cursor: pointer;
    min-block-size: var(--h-row);
  }

  .session-btn::after {
    content: '';
    position: absolute;
    inset: 0;
    border-radius: inherit;
  }

  .session-btn:focus-visible::after {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
  }

  .session-title {
    font-size: var(--text-sm);
    font-weight: 500;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .session-time {
    font-size: var(--text-2xs);
    color: var(--text-muted);
    padding-inline-end: var(--sp-1);
  }

  .delete-btn {
    position: relative;
    z-index: 1;
    display: none;
  }

  .delete-btn:hover {
    color: var(--err-text);
  }

  .session-row:is(:hover, :focus-within) .delete-btn {
    display: inline-grid;
  }

  .session-row:is(:hover, :focus-within) .session-time {
    display: none;
  }

  @media (pointer: coarse) {
    .delete-btn {
      display: inline-grid;
    }

    .session-time {
      display: none;
    }
  }

  .confirm-actions {
    position: relative;
    z-index: 1;
    display: flex;
    align-items: center;
    gap: 2px;
  }

  .confirm-del {
    border: 0;
    border-radius: var(--r-xs);
    background: var(--error-surface);
    color: var(--err-text);
    font-size: var(--text-2xs);
    font-weight: 600;
    padding: 0.2rem 0.45rem;
    cursor: pointer;
    min-block-size: 1.5rem;
  }

  .empty-note {
    margin: var(--sp-4) var(--sp-2);
    font-size: var(--text-sm);
    color: var(--text-muted);
  }

  .sidebar-footer {
    padding: var(--sp-2);
    border-block-start: 1px solid var(--border-faint);
  }

  .footer-row {
    width: 100%;
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    block-size: var(--h-row);
    padding-inline: var(--sp-2);
    border: 0;
    border-radius: var(--r-md);
    background: transparent;
    color: var(--text-muted);
    font-size: var(--text-sm);
    font-weight: 500;
    cursor: pointer;
    transition:
      background-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  .footer-row:hover {
    background: var(--sidebar-row-hover);
    color: var(--text);
  }

  .footer-row[data-attention='true'] {
    color: var(--accent-text);
  }
</style>
