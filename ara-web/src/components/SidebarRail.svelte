<script lang="ts">
  import ThreadDialog from './ThreadDialog.svelte';
  import { railState, shelfExpanded, toggleShelf, SETTLED_PAGE_STEP, type Shelf } from '../lib/sidebarRail.svelte';
  import ThreadRow from './sidebar/ThreadRow.svelte';
  import ThreadShelf from './sidebar/ThreadShelf.svelte';
  import ProjectSection from './sidebar/ProjectSection.svelte';
  import { TOUCH_ONLY_MEDIA_QUERY, isTouchOnly, watchMedia } from '../lib/sheet';
  import {
    buildSidebarModel,
    canTriage,
    parseCustomSnooze,
    type SidebarLayout,
    type SidebarRow,
  } from '../lib/threadLifecycle';
  import { createThreadSwipe } from '../lib/threadSwipe';
  import type { ProjectInfo, SessionSummary, ThreadStatus } from '../lib/types';
  import { SCRATCH_PROJECT_ID } from '../lib/state.svelte';
  import Icon from './Icon.svelte';
  import SidebarHeader from './sidebar/SidebarHeader.svelte';
  import SidebarFilters from './sidebar/SidebarFilters.svelte';
  import SidebarFooter from './sidebar/SidebarFooter.svelte';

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
    /** Clock for lifecycle rules (snooze wake-ups, auto-settle, row ages). */
    lifecycleNow: number;
    autoSettleDays: number | null;
    layout: SidebarLayout;
    /** ISO start of a working thread's run, when known. */
    getRunStartedAt: (projectId: string, threadId: string) => string | null;
    /** The last settle/snooze, offered as Undo for a few seconds. */
    undo: { id: number; label: string } | null;
    onSettle: (projectId: string, sessionId: string) => void;
    onUnsettle: (projectId: string, sessionId: string) => void;
    onSnooze: (projectId: string, sessionId: string, until: string) => void;
    onWake: (projectId: string, sessionId: string) => void;
    onMarkUnread: (projectId: string, sessionId: string) => void;
    onMarkVisited: (projectId: string, sessionId: string) => void;
    onUndo: () => void;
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
    branch?: string | null;
    onOpenPalette?: () => void;
    onOpenSettings: () => void;
    onOpenBots?: () => void;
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
    lifecycleNow,
    autoSettleDays,
    layout,
    getRunStartedAt,
    undo,
    onSettle,
    onUnsettle,
    onSnooze,
    onWake,
    onMarkUnread,
    onMarkVisited,
    onUndo,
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
    branch,
    onOpenPalette,
    onOpenSettings,
    onOpenBots,
    onCollapse,
    onClose,
  }: Props = $props();

  let touchOnly = $state(isTouchOnly());
  let actionMenuKey = $state<string | null>(null);
  let actionMenuMode = $state<'actions' | 'snooze'>('actions');
  /** Value of the custom snooze field while it is open (`null` = showing the presets). */
  let customSnooze = $state<string | null>(null);
  let customSnoozeInvalid = $state(false);
  let deleting = $state<{ projectId: string; sessionId: string; title: string } | null>(null);
  let editingKey = $state<string | null>(null);
  let editingDraft = $state('');

  $effect(() => {
    return watchMedia(TOUCH_ONLY_MEDIA_QUERY, (matches) => {
      touchOnly = matches;
    });
  });

  const scratchProject = $derived(projects.find((p) => p.is_scratch || p.id === SCRATCH_PROJECT_ID) ?? null);
  const workspaceProjects = $derived(projects.filter((p) => !p.is_scratch && p.id !== SCRATCH_PROJECT_ID));

  const projectsById = $derived(new Map(projects.map((p) => [p.id, p])));
  const orderedProjectIds = $derived([
    ...(hubEnabled && scratchProject ? [scratchProject.id] : []),
    ...workspaceProjects.map((p) => p.id),
  ]);
  const searching = $derived(railState.searchQuery.trim().length > 0);
  const multiProject = $derived(orderedProjectIds.length > 1);
  /** The inbox's project filter, ignored once that project is gone or in the folders layout. */
  const scopeProjectId = $derived(
    layout === 'inbox' && railState.scopeProjectId && orderedProjectIds.includes(railState.scopeProjectId)
      ? railState.scopeProjectId
      : null,
  );
  const scopeProject = $derived(scopeProjectId ? (projectsById.get(scopeProjectId) ?? null) : null);

  // Every thread sorted into its section: pinned on top, active inside project folders,
  // snoozed and settled folded away on the shelves below.
  const model = $derived(
    buildSidebarModel({
      projectIds: orderedProjectIds,
      projectSessions,
      getStatus: getThreadStatus,
      nowMs: lifecycleNow,
      autoSettleDays,
      query: railState.searchQuery,
      showArchived,
      layout,
      scopeProjectId,
    }),
  );

  // Working rows show a live run timer, so tick once a second while any thread is working.
  const anyWorking = $derived(
    orderedProjectIds.some((pid) =>
      (projectSessions[pid] ?? []).some((s) => getThreadStatus(pid, s.session_id) === 'running'),
    ),
  );
  let workNow = $state(Date.now());
  $effect(() => {
    if (!anyWorking) return;
    workNow = Date.now();
    const id = setInterval(() => (workNow = Date.now()), 1000);
    return () => clearInterval(id);
  });

  /** A folded shelf still shows the open thread so the selection never disappears. */
  function shelfRows(shelf: Shelf, rows: SidebarRow[]): SidebarRow[] {
    if (!shelfExpanded[shelf] && !searching) {
      return rows.filter((r) => r.projectId === activeProjectId && r.session.session_id === activeThreadId);
    }
    return shelf === 'settled' && !searching ? rows.slice(0, railState.settledVisibleCount) : rows;
  }

  function toggleMenu(rowKey: string, mode: 'actions' | 'snooze' = 'actions') {
    customSnooze = null;
    customSnoozeInvalid = false;
    railState.swipe = null;
    if (actionMenuKey === rowKey && actionMenuMode === mode) {
      actionMenuKey = null;
    } else {
      actionMenuKey = rowKey;
      actionMenuMode = mode;
    }
  }

  function closeMenu() {
    actionMenuKey = null;
    actionMenuMode = 'actions';
    customSnooze = null;
    customSnoozeInvalid = false;
  }

  function submitCustomSnooze(projectId: string, sessionId: string) {
    const until = customSnooze === null ? null : parseCustomSnooze(customSnooze, Date.now());
    if (until === null) {
      customSnoozeInvalid = true;
      return;
    }
    closeMenu();
    onSnooze(projectId, sessionId, until);
  }

  const swipeHandlers = createThreadSwipe({
    get swipe() { return railState.swipe; },
    set swipe(value) { railState.swipe = value; },
    isRowBusy: (key) => editingKey === key || actionMenuKey === key,
    onSettle: (pid, sid) => onSettle(pid, sid),
    onUnsettle: (pid, sid) => onUnsettle(pid, sid),
    onWake: (pid, sid) => onWake(pid, sid),
    toggleMenu,
  });

  /** "Mark unread" only makes sense for a finished run the user has already seen. */
  function canMarkUnread(row: SidebarRow): boolean {
    return canTriage(row.live) && row.status === null && Boolean(row.session.last_run_completed_at);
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
    closeMenu();
  }

  /** The inline action menu can open below the visible part of the list (last row). */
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
    closeMenu();
    const session = projectSessions[projectId]?.find(s => s.session_id === sessionId);
    if (session) deleting = { projectId, sessionId, title: session.title || '' };
  }
</script>

{#if deleting}
  {@const target = deleting}
  <ThreadDialog title={target.title} scratch={target.projectId === SCRATCH_PROJECT_ID}
    onConfirm={() => onDeleteSession(target.projectId, target.sessionId)}
    onClose={() => deleting = null} />
{/if}

<!-- svelte-ignore a11y_autofocus, a11y_no_noninteractive_tabindex -->
<div
  class="sidebar-panel"
  data-slot="sidebar-inner"
  data-drawer-mode={idPrefix}
  tabindex={idPrefix === 'mobile' ? -1 : undefined}
  data-sheet-focus-root={idPrefix === 'mobile' ? '' : undefined}
  autofocus={idPrefix === 'mobile' ? true : undefined}
>
  <SidebarHeader {onOpenPalette} {connectionState} {touchOnly} {onCollapse} {onClose}
    projectName={scopeProject?.name ?? projectsById.get(activeProjectId)?.name ?? 'active project'}
    onNewThread={() => onNewThreadInProject(scopeProjectId ?? activeProjectId)} />

  <div class="sidebar-body">
    {#if branch}
      <div class="branch"><Icon name="git-branch" size={13} /><span>{branch}</span></div>
    {/if}
    <SidebarFilters {idPrefix} {layout} {multiProject} {hubEnabled} {scopeProject}
      {scopeProjectId} {orderedProjectIds} {projectsById} {onRemoveProject}
      {onSearch} {onQuickWork} {showArchived} {onToggleShowArchived} />

    <nav class="session-list" aria-label="Projects and threads" onscroll={() => !railState.swipe?.dragging && (railState.swipe = null)}>
      {#snippet threadRow(row: SidebarRow, variant: 'folder' | 'card' | 'slim')}
        <ThreadRow
          {row}
          {variant}
          {activeProjectId}
          {activeThreadId}
          proj={projectsById.get(row.projectId)}
          {actionMenuKey}
          bind:actionMenuMode
          {editingKey}
          bind:editingDraft
          bind:customSnooze
          bind:customSnoozeInvalid
          swipe={railState.swipe}
          {touchOnly}
          {workNow}
          {lifecycleNow}
          {getRunStartedAt}
          {toggleMenu}
          {closeMenu}
          {swipeHandlers}
          {commitRename}
          {startRename}
          {cancelRename}
          {requestDelete}
          {onSelectThread}
          {onMarkVisited}
          {onSettle}
          {onUnsettle}
          {onWake}
          {onSnooze}
          {onTogglePin}
          {canMarkUnread}
          {onMarkUnread}
          {onToggleArchive}
          {submitCustomSnooze}
        />
      {/snippet}

      {#snippet shelf(kind: Shelf, label: string, rows: SidebarRow[])}
        <ThreadShelf {kind} {label} {rows} shown={shelfRows(kind, rows)}
          expanded={shelfExpanded[kind] || searching} {searching} {multiProject}
          onToggle={() => toggleShelf(kind)} onShowMore={() => (railState.settledVisibleCount += SETTLED_PAGE_STEP)}
          renderRow={threadRow} />
      {/snippet}

      {#snippet projectSection(proj: ProjectInfo, isScratch: boolean)}
        {@const isActiveProject = proj.id === activeProjectId}
        <ProjectSection {proj} {isScratch} {isActiveProject} {hubEnabled}
          collapsed={Boolean(collapsedProjects[proj.id])} threads={model.active[proj.id] ?? []}
          badge={projectActivityBadge(proj.id)}
          emptyText={loading && isActiveProject ? 'Loading…' : searching ? 'No matches.' :
            (projectSessions[proj.id] ?? []).some((s) => showArchived || !s.archived) ? 'Nothing active.' :
              isScratch ? 'No scratch threads yet.' : 'No saved threads yet.'}
          {onToggleProject} {onNewThreadInProject} {onRemoveProject} renderRow={threadRow} />
      {/snippet}

      {#if model.pinned.length > 0}
        <ul class="thread-ul pinned-ul" aria-label="Pinned threads">
          {#each model.pinned as row (row.key)}
            {@render threadRow(row, 'card')}
          {/each}
        </ul>
      {/if}

      {#if layout === 'inbox'}
        {#if model.inbox.length > 0}
          <ul class="thread-ul inbox-ul" aria-label="Inbox">
            {#each model.inbox as row (row.key)}
              {@render threadRow(row, multiProject ? 'card' : 'folder')}
            {/each}
          </ul>
        {:else if model.pinned.length === 0}
          <p class="empty-note">
            {loading
              ? 'Loading…'
              : searching
                ? 'No matches.'
                : model.working.length > 0
                  ? 'Nothing needs you right now.'
                  : model.snoozed.length + model.settled.length > 0
                    ? 'Inbox clear.'
                    : 'No threads yet.'}
          </p>
        {/if}
      {:else}
        {#if hubEnabled && scratchProject}
          {@render projectSection(scratchProject, true)}
        {/if}

        {#each workspaceProjects as proj (proj.id)}
          {@render projectSection(proj, false)}
        {/each}
      {/if}

      {#if model.working.length > 0 || model.snoozed.length > 0 || model.settled.length > 0}
        <div class="shelves">
          {#if model.working.length > 0}
            {@render shelf('working', 'Working', model.working)}
          {/if}
          {#if model.snoozed.length > 0}
            {@render shelf('snoozed', 'Snoozed', model.snoozed)}
          {/if}
          {#if model.settled.length > 0}
            {@render shelf('settled', 'Settled', model.settled)}
          {/if}
        </div>
      {/if}
    </nav>

    <SidebarFooter {undo} {hubEnabled} {authRequired} {onUndo} {onAddProject} {onOpenSettings} {onOpenBots} />
  </div>
</div>

<style>
  .sidebar-panel {
    display: flex;
    flex-direction: column;
    block-size: 100%;
    min-block-size: 0;
  }

  .sidebar-body {
    flex: 1;
    min-block-size: 0;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }

  .branch {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    padding: var(--sp-1) var(--sp-3);
    font: var(--text-xs) var(--font-mono);
    color: var(--text-muted);
  }
  .branch span { min-inline-size: 0; overflow-x: auto; white-space: nowrap; }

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

  .pinned-ul,
  .inbox-ul {
    padding-inline-start: 0;
  }

  /* The native select covers the whole field so it opens the platform picker anywhere you tap. */

  /* Snoozed and Settled sit at the foot of the list, out of the way of the inbox. */
  .shelves {
    margin-block-start: auto;
    padding-block-start: var(--sp-2);
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  @media (max-height: 34rem) {

    .sidebar-body {
      overflow-y: auto;
      overscroll-behavior-y: contain;
    }

    .session-list {
      flex: 1 0 auto;
      overflow-y: visible;
    }
  }

  :global(:root:is([data-keyboard-open='true'], [data-vv-pinned='true'])) .sidebar-panel[data-drawer-mode='mobile'] .sidebar-body {
    overflow-y: auto;
    overscroll-behavior-y: contain;
  }

  :global(:root:is([data-keyboard-open='true'], [data-vv-pinned='true'])) .sidebar-panel[data-drawer-mode='mobile'] .session-list {
    flex: 1 0 auto;
    overflow-y: visible;
  }
</style>
