<script lang="ts">
  import type { SessionSummary } from '../lib/types';

  interface Props {
    sessions: SessionSummary[];
    activeThreadId: string;
    loading: boolean;
    disabled?: boolean;
    idPrefix: string;
    onNew: () => void;
    onFork: () => void;
    onSelect: (sessionId: string) => void;
    onDelete: (sessionId: string) => void;
    onSearch: (query: string) => void;
    onClose?: () => void;
  }

  let {
    sessions,
    activeThreadId,
    loading,
    disabled = false,
    idPrefix,
    onNew,
    onFork,
    onSelect,
    onDelete,
    onSearch,
    onClose,
  }: Props = $props();

  let searchQuery = $state('');

  function handleSearchSubmit(event: SubmitEvent) {
    event.preventDefault();
    onSearch(searchQuery);
  }

  function formatDate(iso: string): string {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '';
    return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
  }
</script>

<div class="sidebar-panel">
  <div class="sidebar-header">
    <span class="sidebar-heading">Sessions</span>
    <div class="sidebar-header-actions">
      <button type="button" class="btn btn-primary" onclick={onNew}>
        New
      </button>
      <button type="button" class="btn" {disabled} onclick={onFork} title="Fork current session">
        Fork
      </button>
      {#if onClose}
        <button
          type="button"
          class="btn btn-ghost"
          onclick={onClose}
          aria-label="Close sessions drawer"
        >
          ✕
        </button>
      {/if}
    </div>
  </div>

  <search class="sidebar-search">
    <form onsubmit={handleSearchSubmit}>
      <label for="{idPrefix}-session-search" class="visually-hidden">Filter sessions</label>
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
    {:else if sessions.length === 0}
      <p class="empty-note">No saved sessions yet.</p>
    {:else}
      <ul>
        {#each sessions as s (s.session_id)}
          {@const active = s.session_id === activeThreadId}
          <li class="session-row" data-active={active}>
            <button
              type="button"
              class="session-btn"
              aria-current={active ? 'page' : undefined}
              {disabled}
              onclick={() => onSelect(s.session_id)}
            >
              <span class="session-title">{s.title || s.session_id.slice(0, 8)}</span>
              <span class="session-meta">
                <span>{s.message_count} msg{s.message_count === 1 ? '' : 's'}</span>
                {#if s.updated_at}
                  <span>· {formatDate(s.updated_at)}</span>
                {/if}
              </span>
            </button>
            <button
              type="button"
              class="btn btn-ghost delete-btn"
              aria-label="Delete session {s.title || s.session_id.slice(0, 8)}"
              onclick={() => onDelete(s.session_id)}
            >
              ✕
            </button>
          </li>
        {/each}
      </ul>
    {/if}
  </nav>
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
    gap: 0.4rem;
    padding: 0.7rem 0.8rem;
    border-block-end: 1px solid var(--border);
  }

  .sidebar-heading {
    font-size: 0.85rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--fg-muted);
  }

  .sidebar-header-actions {
    display: flex;
    align-items: center;
    gap: 0.3rem;
  }

  .sidebar-search {
    padding: 0.6rem 0.8rem;
    border-block-end: 1px solid var(--border);
  }

  .search-input {
    width: 100%;
    padding: 0.4rem 0.6rem;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--surface);
    font-size: 0.86rem;
  }

  .session-list {
    flex: 1;
    overflow-y: auto;
    padding: 0.45rem;
  }

  .session-list ul {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 0.2rem;
  }

  .session-row {
    display: flex;
    align-items: center;
    gap: 0.2rem;
    border-radius: var(--radius-sm);
  }

  .session-row[data-active='true'] {
    background: var(--accent-soft);
  }

  .session-row:hover:not([data-active='true']) {
    background: var(--surface-hover);
  }

  .session-btn {
    flex: 1;
    min-inline-size: 0;
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 0.12rem;
    padding: 0.45rem 0.55rem;
    border: 0;
    background: transparent;
    text-align: start;
    cursor: pointer;
  }

  .session-title {
    font-size: 0.86rem;
    font-weight: 550;
    inline-size: 100%;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .session-meta {
    font-size: 0.75rem;
    color: var(--fg-muted);
    display: flex;
    gap: 0.3rem;
  }

  .delete-btn {
    flex-shrink: 0;
    padding: 0.25rem 0.45rem;
    color: var(--fg-soft);
    font-size: 0.78rem;
  }

  .empty-note {
    margin: 1rem 0.6rem;
    font-size: 0.85rem;
    color: var(--fg-muted);
  }
</style>
