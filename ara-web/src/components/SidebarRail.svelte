<script lang="ts">
  import { formatRelativeTime, makeMonogram } from '../lib/timeline';
  import type { ProjectInfo, SessionSummary, ThreadStatus } from '../lib/types';
  import { SCRATCH_PROJECT_ID } from '../lib/state.svelte';
  import Icon from './Icon.svelte';

  interface Props {
    projects: ProjectInfo[];
    hubEnabled: boolean;
    activeProjectId: string;
    activeThreadId: string;
    projectSessions: Record<string, SessionSummary[]>;
    collapsedProjects: Record<string, boolean>;
    showArchived: boolean;
    loading: boolean;
    authRequired: boolean;
    connectionState: 'connected' | 'running' | 'error' | 'idle';
    idPrefix: string;
    getThreadStatus: (projectId: string, threadId: string) => ThreadStatus;
    isThreadUnread: (projectId: string, threadId: string) => boolean;
    onQuickWork: () => void;
    onNewThreadInProject: (projectId: string) => void;
    onSelectThread: (projectId: string, sessionId: string) => void;
    onRenameSession: (projectId: string, sessionId: string, title: string) => void;
    onTogglePin: (projectId: string, sessionId: string) => void;
    onToggleArchive: (projectId: string, sessionId: string) => void;
    onDeleteSession: (projectId: string, sessionId: string) => void;
    onToggleProject: (projectId: string) => void;
    onAddProject: () => void;
    onRemoveProject: (projectId: string) => void;
    onToggleShowArchived: () => void;
    onSearch: (query: string) => void;
    onOpenSettings: () => void;
    onCollapse?: () => void;
    onClose?: () => void;
  }

  let {
    projects,
    hubEnabled,
    activeProjectId,
    activeThreadId,
    projectSessions,
    collapsedProjects,
    showArchived,
    loading,
    authRequired,
    connectionState,
    idPrefix,
    getThreadStatus,
    isThreadUnread,
    onQuickWork,
    onNewThreadInProject,
    onSelectThread,
    onRenameSession,
    onTogglePin,
    onToggleArchive,
    onDeleteSession,
    onToggleProject,
    onAddProject,
    onRemoveProject,
    onToggleShowArchived,
    onSearch,
    onOpenSettings,
    onCollapse,
    onClose,
  }: Props = $props();

  let searchQuery = $state('');
  let actionMenuKey = $state<string | null>(null);
  let confirmingDeleteKey = $state<string | null>(null);
  let editingKey = $state<string | null>(null);
  let editingDraft = $state('');

  const scratchProject = $derived(projects.find((p) => p.is_scratch || p.id === SCRATCH_PROJECT_ID) ?? null);
  const workspaceProjects = $derived(projects.filter((p) => !p.is_scratch && p.id !== SCRATCH_PROJECT_ID));

  function filteredSessions(projectId: string): SessionSummary[] {
    const raw = projectSessions[projectId] ?? [];
    const q = searchQuery.trim().toLowerCase();
    const visible = raw.filter((s) => {
      if (!showArchived && s.archived) return false;
      if (q) {
        const hay = `${s.title || 'New thread'} ${s.session_id} ${s.model ?? ''} ${s.branch ?? ''}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    // Pinned threads first, then active/running/attention, then newest updated_at
    return [...visible].sort((a, b) => {
      if (Boolean(a.pinned) !== Boolean(b.pinned)) return a.pinned ? -1 : 1;
      return b.updated_at.localeCompare(a.updated_at);
    });
  }

  function projectActivityBadge(projectId: string): { attention: number; running: number } {
    const list = projectSessions[projectId] ?? [];
    let attention = 0;
    let running = 0;
    for (const s of list) {
      const st = getThreadStatus(projectId, s.session_id);
      if (st === 'needs_approval' || st === 'needs_answer') attention += 1;
      else if (st === 'running') running += 1;
    }
    return { attention, running };
  }

  function startRename(projectId: string, s: SessionSummary) {
    editingKey = `${projectId}:${s.session_id}`;
    editingDraft = s.title || '';
    confirmingDeleteKey = null;
  }

  function commitRename(projectId: string, sessionId: string) {
    const cleaned = editingDraft.trim();
    editingKey = null;
    if (cleaned) onRenameSession(projectId, sessionId, cleaned);
  }

  function requestDelete(projectId: string, sessionId: string) {
    const key = `${projectId}:${sessionId}`;
    if (confirmingDeleteKey === key) {
      confirmingDeleteKey = null;
      onDeleteSession(projectId, sessionId);
    } else {
      confirmingDeleteKey = key;
    }
  }
</script>

<div class="sidebar-panel" data-slot="sidebar-inner">
  <div class="sidebar-header">
    <div class="brand-cluster">
      <span class="brand-mark" aria-hidden="true">A</span>
      <span class="brand-name">Ara</span>
      <span class="status-dot" data-state={connectionState} aria-hidden="true"></span>
    </div>

    <div class="sidebar-header-actions">
      <button
        type="button"
        class="icon-btn"
        onclick={() => onNewThreadInProject(activeProjectId)}
        aria-label="New thread in active project"
        title="New thread (⌘⇧O)"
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

  {#if hubEnabled}
    <div class="quick-work-bar">
      <button
        type="button"
        class="quick-work-btn"
        onclick={onQuickWork}
        title="Start a quick one-off thread in Scratch (not tied to a repo)"
      >
        <Icon name="sparkles" size={14} />
        <span>Quick work</span>
        <span class="quick-work-sub">Scratch</span>
      </button>
    </div>
  {/if}

  <search class="sidebar-search">
    <form
      class="search-wrap"
      onsubmit={(e) => {
        e.preventDefault();
        onSearch(searchQuery);
      }}
    >
      <label for="{idPrefix}-session-search" class="visually-hidden">Filter threads</label>
      <span class="search-icon" aria-hidden="true">
        <Icon name="search" size={13} />
      </span>
      <input
        id="{idPrefix}-session-search"
        type="search"
        class="search-input"
        bind:value={searchQuery}
        oninput={() => onSearch(searchQuery)}
        placeholder="Filter threads…"
      />
      <button
        type="button"
        class="archive-filter-btn"
        data-active={showArchived}
        onclick={onToggleShowArchived}
        title={showArchived ? 'Hide archived threads' : 'Show archived threads'}
        aria-label={showArchived ? 'Hide archived threads' : 'Show archived threads'}
        aria-pressed={showArchived}
      >
        <Icon name="archive" size={12} />
      </button>
    </form>
  </search>

  <nav class="session-list" aria-label="Projects and threads">
    {#snippet projectSection(proj: ProjectInfo, isScratch: boolean)}
      {@const collapsed = Boolean(collapsedProjects[proj.id])}
      {@const threads = filteredSessions(proj.id)}
      {@const badge = projectActivityBadge(proj.id)}
      {@const isActiveProject = proj.id === activeProjectId}
      <section class="project-section" data-scratch={isScratch} data-active-project={isActiveProject}>
        <div class="project-row">
          <button
            type="button"
            class="project-toggle"
            aria-expanded={!collapsed}
            onclick={() => onToggleProject(proj.id)}
          >
            <Icon name={collapsed ? 'chevron-right' : 'chevron-down'} size={12} />
            <span class="project-monogram" data-color={proj.color} aria-hidden="true">
              {isScratch ? '✦' : makeMonogram(proj.name)}
            </span>
            <span class="project-title">{proj.name}</span>
            {#if !isScratch && proj.git_branch}
              <span class="project-branch" title={proj.git_branch}>{proj.git_branch}</span>
            {/if}
            {#if badge.attention > 0}
              <span class="proj-badge attention" title="{badge.attention} needing attention">
                {badge.attention}
              </span>
            {:else if badge.running > 0}
              <span class="proj-badge running" title="{badge.running} running">
                {badge.running}
              </span>
            {/if}
          </button>

          <div class="project-actions">
            <button
              type="button"
              class="icon-btn xs"
              onclick={() => onNewThreadInProject(proj.id)}
              aria-label="New thread in {proj.name}"
              title="New thread in {proj.name}"
            >
              <Icon name="plus" size={13} />
            </button>
            {#if hubEnabled && !isScratch && !proj.is_primary}
              <button
                type="button"
                class="icon-btn xs proj-remove"
                onclick={() => onRemoveProject(proj.id)}
                aria-label="Remove {proj.name} from sidebar"
                title="Remove from sidebar"
              >
                <Icon name="x" size={12} />
              </button>
            {/if}
          </div>
        </div>

        {#if !collapsed}
          {#if threads.length === 0}
            <p class="empty-note">
              {loading && isActiveProject
                ? 'Loading…'
                : searchQuery.trim()
                  ? 'No matches.'
                  : isScratch
                    ? 'No scratch threads yet.'
                    : 'No saved threads yet.'}
            </p>
          {:else}
            <ul class="thread-ul">
              {#each threads as s (s.session_id)}
                {@const rowKey = `${proj.id}:${s.session_id}`}
                {@const active = proj.id === activeProjectId && s.session_id === activeThreadId}
                {@const confirming = confirmingDeleteKey === rowKey}
                {@const editing = editingKey === rowKey}
                {@const st = getThreadStatus(proj.id, s.session_id)}
                {@const unread = !active && isThreadUnread(proj.id, s.session_id)}
                <li
                  class="session-row"
                  data-thread-item=""
                  data-active={active}
                  data-archived={Boolean(s.archived)}
                  data-confirming={confirming}
                >
                  {#if editing}
                    <form
                      class="rename-form"
                      onsubmit={(e) => {
                        e.preventDefault();
                        commitRename(proj.id, s.session_id);
                      }}
                    >
                      <!-- svelte-ignore a11y_autofocus -->
                      <input
                        type="text"
                        class="rename-input"
                        bind:value={editingDraft}
                        onkeydown={(e) => {
                          if (e.key === 'Escape') editingKey = null;
                        }}
                        onblur={() => commitRename(proj.id, s.session_id)}
                        autofocus
                      />
                    </form>
                  {:else}
                    <button
                      type="button"
                      class="session-btn"
                      aria-current={active ? 'page' : undefined}
                      onclick={() => {
                        confirmingDeleteKey = null;
                        actionMenuKey = null;
                        onSelectThread(proj.id, s.session_id);
                      }}
                      ondblclick={() => startRename(proj.id, s)}
                    >
                      {#if st === 'running'}
                        <span class="glyph running" title="Running" aria-label="Running">
                          <Icon name="loader-circle" size={12} />
                        </span>
                      {:else if st === 'needs_approval'}
                        <span class="glyph approval" title="Needs approval" aria-label="Needs approval">
                          <Icon name="shield-alert" size={12} />
                        </span>
                      {:else if st === 'needs_answer'}
                        <span class="glyph answer" title="Waiting for answer" aria-label="Waiting for answer">
                          <Icon name="message-circle-question" size={12} />
                        </span>
                      {:else if unread}
                        <span class="unread-dot" title="Unread update" aria-label="Unread"></span>
                      {:else if s.pinned}
                        <span class="glyph pinned" title="Pinned" aria-hidden="true">
                          <Icon name="pin" size={11} />
                        </span>
                      {/if}
                      <span class="session-title">{s.title || 'New thread'}</span>
                    </button>

                    {#if confirming}
                      <div class="confirm-actions">
                        <button
                          type="button"
                          class="confirm-del"
                          onclick={() => requestDelete(proj.id, s.session_id)}
                        >
                          Delete
                        </button>
                        <button
                          type="button"
                          class="icon-btn xs"
                          onclick={() => {
                            confirmingDeleteKey = null;
                          }}
                          aria-label="Cancel delete"
                        >
                          <Icon name="x" size={12} />
                        </button>
                      </div>
                    {:else}
                      <span class="session-time">{formatRelativeTime(s.updated_at)}</span>
                      <button
                        type="button"
                        class="icon-btn thread-actions-toggle"
                        aria-label="Thread actions for {s.title || 'New thread'}"
                        aria-expanded={actionMenuKey === rowKey}
                        onclick={() => actionMenuKey = actionMenuKey === rowKey ? null : rowKey}
                      >···</button>
                      {#if actionMenuKey === rowKey}
                        <div class="row-actions" role="group" aria-label="Thread actions">
                          <button
                            type="button"
                            class="icon-btn xs"
                            title="Rename"
                            aria-label="Rename thread"
                            onclick={() => startRename(proj.id, s)}
                          >
                            <Icon name="pencil" size={12} />
                          </button>
                          <button
                            type="button"
                            class="icon-btn xs"
                            title={s.pinned ? 'Unpin' : 'Pin'}
                            aria-label={s.pinned ? 'Unpin thread' : 'Pin thread'}
                            onclick={() => onTogglePin(proj.id, s.session_id)}
                          >
                            <Icon name="pin" size={12} />
                          </button>
                          <button
                            type="button"
                            class="icon-btn xs"
                            title={s.archived ? 'Restore' : 'Archive'}
                            aria-label={s.archived ? 'Restore thread' : 'Archive thread'}
                            onclick={() => onToggleArchive(proj.id, s.session_id)}
                          >
                            <Icon name="archive" size={12} />
                          </button>
                          <button
                            type="button"
                            class="icon-btn xs"
                            title="Delete"
                            aria-label="Delete thread"
                            onclick={() => requestDelete(proj.id, s.session_id)}
                          >
                            <Icon name="trash-2" size={12} />
                          </button>
                        </div>
                      {/if}
                    {/if}
                  {/if}
                </li>
              {/each}
            </ul>
          {/if}
        {/if}
      </section>
    {/snippet}

    {#if hubEnabled && scratchProject}
      {@render projectSection(scratchProject, true)}
    {/if}

    {#each workspaceProjects as proj (proj.id)}
      {@render projectSection(proj, false)}
    {/each}
  </nav>

  <div class="sidebar-footer">
    {#if hubEnabled}
      <button type="button" class="footer-row" onclick={onAddProject}>
        <Icon name="folder-plus" size={14} />
        <span>Add project…</span>
      </button>
    {/if}
    <button
      type="button"
      class="footer-row"
      data-attention={authRequired}
      onclick={onOpenSettings}
    >
      <Icon name={authRequired ? 'key-round' : 'settings'} size={14} />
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

  .quick-work-bar {
    padding: 0 var(--sp-2) var(--sp-1h);
  }

  .quick-work-btn {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    inline-size: 100%;
    block-size: 2rem;
    padding-inline: var(--sp-2h);
    border-radius: var(--r-md);
    border: 1px solid var(--border-faint);
    background: var(--surface);
    color: var(--text);
    font-size: var(--text-xs);
    font-weight: 500;
    cursor: pointer;
    transition:
      background-color var(--dur-1) var(--ease-out),
      border-color var(--dur-1) var(--ease-out);
  }

  .quick-work-btn:hover {
    background: var(--wash-hover);
    border-color: var(--border);
  }

  .quick-work-sub {
    margin-inline-start: auto;
    font-size: var(--text-2xs);
    color: var(--text-muted);
    font-weight: 400;
  }

  .sidebar-search {
    padding: var(--sp-0h) var(--sp-2) var(--sp-2);
  }

  .search-wrap {
    position: relative;
    display: flex;
    align-items: center;
    gap: var(--sp-1);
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
    flex: 1;
    min-inline-size: 0;
    block-size: var(--h-control-sm);
    padding-inline: 1.75rem var(--sp-2);
    border-radius: var(--r-md);
    border: 1px solid transparent;
    background: var(--wash-hover);
    color: var(--text);
    font-size: var(--text-xs);
    outline: none;
  }

  .search-input:focus {
    background: var(--surface);
    border-color: var(--ring);
  }

  .archive-filter-btn {
    display: grid;
    place-items: center;
    inline-size: var(--h-control-sm);
    block-size: var(--h-control-sm);
    border-radius: var(--r-md);
    border: 1px solid transparent;
    background: transparent;
    color: var(--icon-muted);
    cursor: pointer;
    flex-shrink: 0;
  }

  .archive-filter-btn:hover,
  .archive-filter-btn[data-active='true'] {
    background: var(--wash-hover);
    color: var(--accent-text);
  }

  .session-list {
    flex: 1;
    min-block-size: 0;
    overflow-y: auto;
    overscroll-behavior-y: contain;
    padding: 0 var(--sp-2) var(--sp-2);
    display: flex;
    flex-direction: column;
    gap: var(--sp-2h);
  }

  .project-section {
    display: flex;
    flex-direction: column;
    gap: 2px;
  }

  .project-row {
    display: flex;
    align-items: center;
    gap: 2px;
    min-block-size: 1.85rem;
    padding-inline: var(--sp-1);
    border-radius: var(--r-md);
  }

  .project-row:hover {
    background: var(--wash-hover);
  }

  .project-toggle {
    all: unset;
    flex: 1;
    min-inline-size: 0;
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    cursor: pointer;
    color: var(--text-muted);
    padding-block: 0.25rem;
  }

  .project-section[data-active-project='true'] .project-title {
    color: var(--text);
    font-weight: 600;
  }

  .project-monogram {
    inline-size: 1.2rem;
    block-size: 1.2rem;
    border-radius: var(--r-xs);
    background: var(--accent-surface);
    color: var(--text);
    display: grid;
    place-items: center;
    font-size: 0.62rem;
    font-weight: 600;
    flex-shrink: 0;
  }

  .project-monogram[data-color='amber'] {
    background: rgba(245, 158, 11, 0.16);
  }
  .project-monogram[data-color='emerald'] {
    background: rgba(16, 185, 129, 0.16);
  }
  .project-monogram[data-color='violet'] {
    background: rgba(139, 92, 246, 0.16);
  }
  .project-monogram[data-color='rose'] {
    background: rgba(244, 63, 94, 0.16);
  }
  .project-monogram[data-color='cyan'] {
    background: rgba(6, 182, 212, 0.16);
  }

  .project-title {
    font-size: var(--text-xs);
    font-weight: 500;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .project-branch {
    font-family: var(--font-mono);
    font-size: 0.65rem;
    color: var(--text-faint);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    max-inline-size: 5.5rem;
  }

  .proj-badge {
    font-family: var(--font-mono);
    font-size: 0.65rem;
    font-weight: 600;
    padding: 0 0.35rem;
    border-radius: var(--r-full);
    flex-shrink: 0;
  }

  .proj-badge.attention {
    background: var(--warning-surface);
    color: var(--warn-text);
  }

  .proj-badge.running {
    background: var(--accent-surface);
    color: var(--accent-text);
  }

  .project-actions {
    display: flex;
    align-items: center;
    gap: 1px;
    flex-shrink: 0;
  }

  @media (hover: hover) and (pointer: fine) {
    .proj-remove { opacity: 0; }
    .project-row:hover .proj-remove,
    .proj-remove:focus-visible { opacity: 1; }
  }

  .thread-ul {
    list-style: none;
    margin: 0;
    padding: 0 0 0 var(--sp-1h);
    display: flex;
    flex-direction: column;
    gap: 1px;
  }

  .session-row {
    position: relative;
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto auto;
    align-items: center;
    gap: var(--sp-1);
    min-block-size: var(--h-row);
    padding-inline: var(--sp-2) var(--sp-1);
    border-radius: var(--r-md);
    color: var(--text-muted);
    transition:
      background-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  .session-row[data-archived='true'] {
    opacity: 0.65;
  }

  .session-row:hover {
    background: var(--sidebar-row-hover);
    color: var(--text);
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

  .session-title {
    font-size: var(--text-xs);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .glyph {
    display: inline-grid;
    place-items: center;
    flex-shrink: 0;
  }

  .glyph.running {
    color: var(--accent-text);
    animation: ara-spin 1s linear infinite;
  }

  .glyph.approval {
    color: var(--warn-text);
    animation: ara-pulse 1.5s ease-in-out infinite;
  }

  .glyph.answer {
    color: var(--info, #38bdf8);
    animation: ara-pulse 1.5s ease-in-out infinite;
  }

  .glyph.pinned {
    color: var(--text-faint);
  }

  .unread-dot {
    inline-size: 6px;
    block-size: 6px;
    border-radius: 50%;
    background: var(--accent);
    flex-shrink: 0;
  }

  .session-time {
    font-size: var(--text-2xs);
    color: var(--text-faint);
    white-space: nowrap;
    padding-inline-end: 2px;
  }

  .row-actions {
    grid-column: 1 / -1;
    display: flex;
    justify-content: flex-end;
    gap: var(--sp-1);
  }

  .thread-actions-toggle {
    font-weight: 700;
  }

  .icon-btn.xs {
    inline-size: 1.4rem;
    block-size: 1.4rem;
  }

  .rename-form {
    grid-column: 1 / -1;
    display: flex;
  }

  .rename-input {
    inline-size: 100%;
    block-size: 1.65rem;
    padding-inline: var(--sp-1h);
    border-radius: var(--r-sm);
    border: 1px solid var(--ring);
    background: var(--surface);
    color: var(--text);
    font-size: var(--text-xs);
  }

  .confirm-actions {
    display: inline-flex;
    align-items: center;
    gap: 2px;
  }

  .confirm-del {
    border: none;
    border-radius: var(--r-sm);
    background: var(--danger, #ef4444);
    color: #fff;
    font-size: var(--text-2xs);
    font-weight: 600;
    padding: 0.15rem 0.45rem;
    cursor: pointer;
  }

  .empty-note {
    margin: 0;
    padding: var(--sp-1) var(--sp-3);
    font-size: var(--text-2xs);
    color: var(--text-faint);
  }

  .sidebar-footer {
    border-top: 1px solid var(--border-faint);
    padding: var(--sp-1h) var(--sp-2);
    display: flex;
    flex-direction: column;
    gap: 2px;
  }

  .footer-row {
    all: unset;
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    block-size: 2rem;
    padding-inline: var(--sp-2);
    border-radius: var(--r-md);
    font-size: var(--text-xs);
    color: var(--text-muted);
    cursor: pointer;
  }

  .footer-row:hover {
    background: var(--wash-hover);
    color: var(--text);
  }

  .footer-row[data-attention='true'] {
    color: var(--accent-text);
  }

  @keyframes ara-spin {
    to {
      transform: rotate(360deg);
    }
  }

  @keyframes ara-pulse {
    0%,
    100% {
      opacity: 1;
    }
    50% {
      opacity: 0.45;
    }
  }
</style>
