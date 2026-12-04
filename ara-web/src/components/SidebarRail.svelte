<script module lang="ts">
  // Shared across desktop and mobile SidebarRail instances so rotating across
  // the 60rem breakpoint never leaves one instance with an empty search box over
  // a server-filtered list (ipads F-3).
  let sharedSearchQuery = $state('');

  export function resetSidebarSearchQuery() {
    sharedSearchQuery = '';
  }

  export function getSidebarSearchQuery(): string {
    return sharedSearchQuery;
  }
</script>

<script lang="ts">
  import { TOUCH_ONLY_MEDIA_QUERY, isTouchOnly, watchMedia } from '../lib/sheet';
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

  let searchInputEl: HTMLInputElement | undefined = $state();
  let touchOnly = $state(isTouchOnly());
  let actionMenuKey = $state<string | null>(null);
  let confirmingDeleteKey = $state<string | null>(null);
  let editingKey = $state<string | null>(null);
  let editingDraft = $state('');

  $effect(() => {
    return watchMedia(TOUCH_ONLY_MEDIA_QUERY, (matches) => {
      touchOnly = matches;
    });
  });

  const scratchProject = $derived(projects.find((p) => p.is_scratch || p.id === SCRATCH_PROJECT_ID) ?? null);
  const workspaceProjects = $derived(projects.filter((p) => !p.is_scratch && p.id !== SCRATCH_PROJECT_ID));

  function filteredSessions(projectId: string): SessionSummary[] {
    const raw = projectSessions[projectId] ?? [];
    const q = sharedSearchQuery.trim().toLowerCase();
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

  function clearSearch() {
    sharedSearchQuery = '';
    onSearch('');
    searchInputEl?.focus();
  }

  function startRename(projectId: string, s: SessionSummary) {
    editingKey = `${projectId}:${s.session_id}`;
    editingDraft = s.title || '';
    actionMenuKey = null;
    confirmingDeleteKey = null;
  }

  /** The inline action menu can open below the visible part of the list (last row). */
  function revealInList(node: HTMLElement) {
    node.scrollIntoView({ block: 'nearest' });
  }

  /** Focus the rename field as soon as it mounts, while the tap that opened it still counts
   *  as a user gesture (iOS only raises the keyboard for gesture-driven focus). */
  function focusOnMount(node: HTMLInputElement) {
    node.focus();
    node.select();
  }

  function cancelRename() {
    editingKey = null;
    editingDraft = '';
  }

  function commitRename(projectId: string, sessionId: string) {
    const expectedKey = `${projectId}:${sessionId}`;
    if (editingKey !== expectedKey) return;
    const cleaned = editingDraft.trim();
    editingKey = null;
    if (cleaned) onRenameSession(projectId, sessionId, cleaned);
  }

  function requestDelete(projectId: string, sessionId: string) {
    const key = `${projectId}:${sessionId}`;
    if (confirmingDeleteKey === key) {
      confirmingDeleteKey = null;
      actionMenuKey = null;
      onDeleteSession(projectId, sessionId);
    } else {
      confirmingDeleteKey = key;
      actionMenuKey = null;
    }
  }
</script>

<!-- svelte-ignore a11y_autofocus, a11y_no_noninteractive_tabindex -->
<div
  class="sidebar-panel"
  data-slot="sidebar-inner"
  data-drawer-mode={idPrefix}
  tabindex={idPrefix === 'mobile' ? -1 : undefined}
  data-sheet-focus-root={idPrefix === 'mobile' ? '' : undefined}
  autofocus={idPrefix === 'mobile' ? true : undefined}
>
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
        title={touchOnly ? 'New thread' : 'New thread (⌘⇧O)'}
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

  <div class="sidebar-body">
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
          onSearch(sharedSearchQuery);
        }}
      >
        <div class="search-field">
          <label for="{idPrefix}-session-search" class="visually-hidden">Filter threads</label>
          <span class="search-icon" aria-hidden="true">
            <Icon name="search" size={13} />
          </span>
          <input
            bind:this={searchInputEl}
            id="{idPrefix}-session-search"
            type="text"
            role="searchbox"
            inputmode="search"
            enterkeyhint="search"
            autocomplete="off"
            spellcheck={false}
            class="search-input"
            bind:value={sharedSearchQuery}
            oninput={() => onSearch(sharedSearchQuery)}
            placeholder="Filter threads…"
          />
          {#if sharedSearchQuery.length > 0}
            <button
              type="button"
              class="icon-btn search-clear-btn"
              onclick={clearSearch}
              aria-label="Clear filter"
              title="Clear filter"
            >
              <Icon name="circle-x" size={13} />
            </button>
          {/if}
        </div>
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
                  : sharedSearchQuery.trim()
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
                        <input
                          type="text"
                          class="rename-input"
                          aria-label="Rename thread"
                          enterkeyhint="done"
                          bind:value={editingDraft}
                          onkeydown={(e) => {
                            if (e.isComposing || e.keyCode === 229) return;
                            if (e.key === 'Escape') {
                              e.preventDefault();
                              e.stopPropagation();
                              cancelRename();
                            }
                          }}
                          onblur={() => commitRename(proj.id, s.session_id)}
                          onfocus={(e) => {
                            // iOS: wait for the keyboard, then keep the field above it.
                            const el = e.currentTarget;
                            setTimeout(() => el.isConnected && el.scrollIntoView({ block: 'center' }), 350);
                          }}
                          use:focusOnMount
                        />
                        <!-- Touch has no Escape key. preventDefault on pointerdown keeps focus in the
                             input, so the blur handler does not save before Cancel runs. -->
                        <button
                          type="button"
                          class="icon-btn rename-action"
                          title="Cancel rename"
                          aria-label="Cancel rename"
                          onpointerdown={(e) => e.preventDefault()}
                          onclick={cancelRename}
                        >
                          <Icon name="x" size={14} />
                        </button>
                        <button
                          type="submit"
                          class="icon-btn rename-action"
                          title="Save name"
                          aria-label="Save name"
                          onpointerdown={(e) => e.preventDefault()}
                        >
                          <Icon name="check" size={14} />
                        </button>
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
                          onclick={() => (actionMenuKey = actionMenuKey === rowKey ? null : rowKey)}
                        >
                          ···
                        </button>
                        {#if actionMenuKey === rowKey}
                          <div class="row-actions" role="group" aria-label="Thread actions" use:revealInList>
                            <button
                              type="button"
                              class="row-action-btn"
                              title="Rename thread"
                              aria-label="Rename thread"
                              onclick={() => startRename(proj.id, s)}
                            >
                              <Icon name="pencil" size={12} />
                              <span>Rename</span>
                            </button>
                            <button
                              type="button"
                              class="row-action-btn"
                              title={s.pinned ? 'Unpin thread' : 'Pin thread'}
                              aria-label={s.pinned ? 'Unpin thread' : 'Pin thread'}
                              onclick={() => {
                                actionMenuKey = null;
                                onTogglePin(proj.id, s.session_id);
                              }}
                            >
                              <Icon name="pin" size={12} />
                              <span>{s.pinned ? 'Unpin' : 'Pin'}</span>
                            </button>
                            <button
                              type="button"
                              class="row-action-btn"
                              title={s.archived ? 'Restore thread' : 'Archive thread'}
                              aria-label={s.archived ? 'Restore thread' : 'Archive thread'}
                              onclick={() => {
                                actionMenuKey = null;
                                onToggleArchive(proj.id, s.session_id);
                              }}
                            >
                              <Icon name="archive" size={12} />
                              <span>{s.archived ? 'Restore' : 'Archive'}</span>
                            </button>
                            <button
                              type="button"
                              class="row-action-btn"
                              data-tone="danger"
                              title="Delete thread"
                              aria-label="Delete thread"
                              onclick={() => requestDelete(proj.id, s.session_id)}
                            >
                              <Icon name="trash-2" size={12} />
                              <span>Delete</span>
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
    flex-shrink: 0;
  }

  .sidebar-body {
    flex: 1;
    min-block-size: 0;
    display: flex;
    flex-direction: column;
    overflow: hidden;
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
    flex-shrink: 0;
  }

  .quick-work-btn {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    inline-size: 100%;
    min-inline-size: 0;
    min-block-size: var(--h-control);
    padding-inline: var(--sp-3);
    box-sizing: border-box;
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

  @media (hover: hover) {
    .quick-work-btn:hover {
      background: var(--wash-hover);
      border-color: var(--border);
    }
  }

  .quick-work-btn:active {
    background: var(--wash-press);
    border-color: var(--border);
  }

  .quick-work-sub {
    margin-inline-start: auto;
    font-size: var(--text-2xs);
    color: var(--text-muted);
    font-weight: 400;
    flex-shrink: 0;
  }

  .sidebar-search {
    padding: var(--sp-0h) var(--sp-2) var(--sp-2);
    flex-shrink: 0;
  }

  .search-wrap {
    display: flex;
    align-items: center;
    gap: var(--sp-1);
  }

  .search-field {
    position: relative;
    flex: 1;
    min-inline-size: 0;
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
    inline-size: 100%;
    min-inline-size: 0;
    block-size: var(--h-control-sm);
    padding-inline: 1.75rem 2.25rem;
    border-radius: var(--r-md);
    border: 1px solid transparent;
    background: var(--wash-hover);
    color: var(--text);
    font-size: var(--text-xs);
    outline: none;
  }

  /* Replace WebKit's unlabeled native search cancel button with our labeled button */
  .search-input::-webkit-search-cancel-button {
    -webkit-appearance: none;
    appearance: none;
  }

  .search-clear-btn {
    position: absolute;
    inset-inline-end: 0;
  }

  .search-input:focus {
    background: var(--surface);
    border-color: var(--ring);
  }

  .archive-filter-btn {
    display: grid;
    place-items: center;
    min-inline-size: max(var(--h-control-sm), var(--target-size));
    min-block-size: max(var(--h-control-sm), var(--target-size));
    inline-size: max(var(--h-control-sm), var(--target-size));
    block-size: max(var(--h-control-sm), var(--target-size));
    border-radius: var(--r-md);
    border: 1px solid transparent;
    background: transparent;
    color: var(--icon-muted);
    cursor: pointer;
    flex-shrink: 0;
  }

  .archive-filter-btn[data-active='true'] {
    background: var(--wash-hover);
    color: var(--accent-text);
  }

  @media (hover: hover) {
    .archive-filter-btn:hover {
      background: var(--wash-hover);
      color: var(--accent-text);
    }
  }

  .archive-filter-btn:active {
    background: var(--wash-press);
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
    gap: var(--sp-2h, 0.625rem);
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
    transition: background-color var(--dur-1) var(--ease-out);
  }

  @media (hover: hover) {
    .project-row:hover {
      background: var(--wash-hover);
    }
  }

  .project-row:has(.project-toggle:active) {
    background: var(--wash-press);
  }

  .project-toggle {
    all: unset;
    flex: 1;
    min-inline-size: 0;
    min-block-size: var(--target-size);
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    cursor: pointer;
    color: var(--text-muted);
    padding-block: 0.25rem;
    border-radius: var(--r-sm);
  }

  .project-toggle:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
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
    color: var(--text-muted);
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
    opacity: 0.78;
  }

  @media (hover: hover) {
    .session-row:hover {
      background: var(--sidebar-row-hover);
      color: var(--text);
    }
  }

  .session-row:has(.session-btn:active) {
    background: var(--sidebar-row-active);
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
    border-radius: var(--r-sm);
  }

  .session-btn:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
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
    color: var(--text-muted);
    white-space: nowrap;
    padding-inline-end: 2px;
  }

  .row-actions {
    grid-column: 1 / -1;
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: var(--sp-1);
    padding: var(--sp-1);
    margin-block: var(--sp-0h) var(--sp-1);
    border-radius: var(--r-md);
    border: 1px solid var(--border-faint);
    background: var(--surface);
  }

  .row-action-btn {
    all: unset;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: var(--sp-1h);
    min-block-size: max(1.75rem, var(--target-size));
    padding: var(--sp-1) var(--sp-2);
    border-radius: var(--r-sm);
    font-size: var(--text-2xs);
    font-weight: 500;
    color: var(--text-muted);
    cursor: pointer;
    box-sizing: border-box;
    transition:
      background-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  .row-action-btn[data-tone='danger'] {
    color: var(--err-text);
  }

  @media (hover: hover) {
    .row-action-btn:hover {
      background: var(--wash-hover);
      color: var(--text);
    }

    .row-action-btn[data-tone='danger']:hover {
      background: var(--error-surface);
      color: var(--err-text);
    }
  }

  .row-action-btn:active {
    background: var(--wash-press);
    color: var(--text);
  }

  .row-action-btn[data-tone='danger']:active {
    background: var(--error-surface);
    color: var(--err-text);
  }

  .row-action-btn:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
  }

  .thread-actions-toggle {
    font-weight: 700;
    color: var(--text-muted);
  }

  .icon-btn.xs {
    inline-size: 1.4rem;
    block-size: 1.4rem;
  }

  .rename-form {
    grid-column: 1 / -1;
    display: flex;
  }

  .rename-form {
    align-items: center;
    gap: 2px;
  }

  /* Explicit Cancel / Save only where there is no Escape key or hover. */
  .rename-action {
    display: none;
    flex-shrink: 0;
  }

  @media (hover: none), (pointer: coarse) {
    .rename-action {
      display: inline-grid;
      place-items: center;
      min-inline-size: 2rem;
      min-block-size: 2rem;
    }
  }

  .rename-input {
    flex: 1;
    min-inline-size: 0;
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
    border: 1px solid color-mix(in oklab, var(--err) 35%, transparent);
    border-radius: var(--r-sm);
    background: var(--error-surface);
    color: var(--err-text);
    font-size: var(--text-2xs);
    font-weight: 600;
    min-block-size: max(1.6rem, var(--target-size));
    padding: 0.15rem 0.45rem;
    cursor: pointer;
  }

  .confirm-del:active {
    background: color-mix(in oklab, var(--err) 22%, transparent);
  }

  .empty-note {
    margin: 0;
    padding: var(--sp-1) var(--sp-3);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .sidebar-footer {
    border-top: 1px solid var(--border-faint);
    padding: var(--sp-1h) var(--sp-2);
    display: flex;
    flex-direction: column;
    gap: 2px;
    flex-shrink: 0;
  }

  /* On short landscape viewports (phones in landscape, Duo closed landscape) and
   * whenever the virtual keyboard is open inside the mobile drawer, scroll the
   * entire drawer body as one region so fixed chrome/footer never crush the
   * projects & threads list to zero rows. */
  @media (max-height: 34rem) {
    .sidebar-header {
      min-block-size: 2.5rem;
      padding-block: var(--sp-1);
    }

    .sidebar-body {
      overflow-y: auto;
      overscroll-behavior-y: contain;
    }

    .session-list {
      flex: 1 0 auto;
      overflow-y: visible;
    }
  }

  :global(:root[data-keyboard-open='true']) .sidebar-panel[data-drawer-mode='mobile'] .sidebar-header,
  :global(:root[data-vv-pinned='true']) .sidebar-panel[data-drawer-mode='mobile'] .sidebar-header {
    min-block-size: 2.5rem;
    padding-block: var(--sp-1);
  }

  :global(:root[data-keyboard-open='true']) .sidebar-panel[data-drawer-mode='mobile'] .sidebar-body,
  :global(:root[data-vv-pinned='true']) .sidebar-panel[data-drawer-mode='mobile'] .sidebar-body {
    overflow-y: auto;
    overscroll-behavior-y: contain;
  }

  :global(:root[data-keyboard-open='true']) .sidebar-panel[data-drawer-mode='mobile'] .sidebar-search,
  :global(:root[data-vv-pinned='true']) .sidebar-panel[data-drawer-mode='mobile'] .sidebar-search {
    position: sticky;
    inset-block-start: 0;
    z-index: 2;
    background: var(--sidebar);
  }

  :global(:root[data-keyboard-open='true']) .sidebar-panel[data-drawer-mode='mobile'] .session-list,
  :global(:root[data-vv-pinned='true']) .sidebar-panel[data-drawer-mode='mobile'] .session-list {
    flex: 1 0 auto;
    overflow-y: visible;
  }

  .footer-row {
    all: unset;
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    min-block-size: var(--h-row);
    padding-inline: var(--sp-2);
    border-radius: var(--r-md);
    font-size: var(--text-xs);
    color: var(--text-muted);
    cursor: pointer;
    transition:
      background-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  @media (hover: hover) {
    .footer-row:hover {
      background: var(--wash-hover);
      color: var(--text);
    }
  }

  .footer-row:active {
    background: var(--wash-press);
    color: var(--text);
  }

  .footer-row:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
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
