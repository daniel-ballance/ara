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

  // The Snoozed and Settled shelves start folded; the choice is shared by both instances
  // and remembered across reloads.
  type Shelf = 'working' | 'snoozed' | 'settled';
  const SHELF_STORAGE_PREFIX = 'ara.web.sidebar.shelf.';
  const SETTLED_PAGE_INITIAL = 10;
  const SETTLED_PAGE_STEP = 25;

  function readShelfExpanded(shelf: Shelf): boolean {
    // Working stays open unless folded by hand: it is what the agents are doing right now.
    const fallback = shelf === 'working';
    try {
      const raw = localStorage.getItem(SHELF_STORAGE_PREFIX + shelf);
      return raw === null ? fallback : raw === 'true';
    } catch {
      return fallback;
    }
  }

  let shelfExpanded = $state<Record<Shelf, boolean>>({
    working: readShelfExpanded('working'),
    snoozed: readShelfExpanded('snoozed'),
    settled: readShelfExpanded('settled'),
  });
  let settledVisibleCount = $state(SETTLED_PAGE_INITIAL);
  /** Inbox project filter (`null` = all projects), shared by both instances. */
  let sharedScopeProjectId = $state<string | null>(null);

  // Swipe-to-triage on touch: one row at a time slides left to reveal its actions.
  const SWIPE_ACTION_WIDTH = 60;
  const SWIPE_COMMIT_RATIO = 0.6;
  let swipe = $state<{ key: string; x: number; dragging: boolean; armed: boolean } | null>(null);

  function toggleShelf(shelf: Shelf) {
    const next = !shelfExpanded[shelf];
    shelfExpanded[shelf] = next;
    if (shelf === 'settled') settledVisibleCount = SETTLED_PAGE_INITIAL;
    try {
      localStorage.setItem(SHELF_STORAGE_PREFIX + shelf, String(next));
    } catch {
      // ignore
    }
  }
</script>

<script lang="ts">
  import { TOUCH_ONLY_MEDIA_QUERY, isTouchOnly, watchMedia } from '../lib/sheet';
  import {
    buildSidebarModel,
    canTriage,
    compactAge,
    parseCustomSnooze,
    rowRecedes,
    snoozeOptions,
    snoozeRemaining,
    toLocalInputValue,
    workingDuration,
    type SidebarLayout,
    type SidebarRow,
  } from '../lib/threadLifecycle';
  import { makeMonogram } from '../lib/timeline';
  import type { IconName } from '../lib/icons';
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
    onOpenSettings,
    onCollapse,
    onClose,
  }: Props = $props();

  let searchInputEl: HTMLInputElement | undefined = $state();
  let touchOnly = $state(isTouchOnly());
  let actionMenuKey = $state<string | null>(null);
  let actionMenuMode = $state<'actions' | 'snooze'>('actions');
  /** Value of the custom snooze field while it is open (`null` = showing the presets). */
  let customSnooze = $state<string | null>(null);
  let customSnoozeInvalid = $state(false);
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

  const projectsById = $derived(new Map(projects.map((p) => [p.id, p])));
  const orderedProjectIds = $derived([
    ...(hubEnabled && scratchProject ? [scratchProject.id] : []),
    ...workspaceProjects.map((p) => p.id),
  ]);
  const searching = $derived(sharedSearchQuery.trim().length > 0);
  const multiProject = $derived(orderedProjectIds.length > 1);
  /** The inbox's project filter, ignored once that project is gone or in the folders layout. */
  const scopeProjectId = $derived(
    layout === 'inbox' && sharedScopeProjectId && orderedProjectIds.includes(sharedScopeProjectId)
      ? sharedScopeProjectId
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
      query: sharedSearchQuery,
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
    return shelf === 'settled' && !searching ? rows.slice(0, settledVisibleCount) : rows;
  }

  function toggleMenu(rowKey: string, mode: 'actions' | 'snooze' = 'actions') {
    confirmingDeleteKey = null;
    customSnooze = null;
    customSnoozeInvalid = false;
    swipe = null;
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

  // ── Swipe actions (touch) ──────────────────────────────────────────────
  type SwipeAction = { id: 'settle' | 'unsettle' | 'wake' | 'snooze'; label: string; icon: IconName };

  /** Left-to-right as revealed; the first one is what a full swipe does. */
  function swipeActionsFor(row: SidebarRow): SwipeAction[] {
    if (row.section === 'settled') return [{ id: 'unsettle', label: 'Un-settle', icon: 'undo-2' }];
    if (row.section === 'snoozed') return [{ id: 'wake', label: 'Wake', icon: 'alarm-clock-off' }];
    if (!canTriage(row.live)) return [];
    return [
      { id: 'settle', label: 'Settle', icon: 'check' },
      { id: 'snooze', label: 'Snooze', icon: 'clock' },
    ];
  }

  function runSwipeAction(row: SidebarRow, id: SwipeAction['id']) {
    const pid = row.projectId;
    const sid = row.session.session_id;
    swipe = null;
    if (id === 'settle') onSettle(pid, sid);
    else if (id === 'unsettle') onUnsettle(pid, sid);
    else if (id === 'wake') onWake(pid, sid);
    else toggleMenu(row.key, 'snooze');
  }

  let drag: {
    row: SidebarRow;
    pointerId: number;
    startX: number;
    startY: number;
    baseX: number;
    width: number;
    openWidth: number;
    locked: boolean;
  } | null = null;
  let suppressClickUntil = 0;

  function swipeStart(e: PointerEvent, row: SidebarRow) {
    if (e.pointerType !== 'touch' || editingKey === row.key || actionMenuKey === row.key) return;
    if (e.target instanceof Element && e.target.closest('.swipe-actions')) return;
    const actions = swipeActionsFor(row);
    if (swipe && swipe.key !== row.key) swipe = null;
    if (actions.length === 0) return;
    drag = {
      row,
      pointerId: e.pointerId,
      startX: e.clientX,
      startY: e.clientY,
      baseX: swipe?.key === row.key ? swipe.x : 0,
      width: (e.currentTarget as HTMLElement).offsetWidth,
      openWidth: actions.length * SWIPE_ACTION_WIDTH,
      locked: false,
    };
  }

  function swipeMove(e: PointerEvent) {
    if (!drag || e.pointerId !== drag.pointerId) return;
    const dx = e.clientX - drag.startX;
    const dy = e.clientY - drag.startY;
    if (!drag.locked) {
      if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
      if (Math.abs(dx) <= Math.abs(dy) * 1.2) {
        drag = null; // a vertical scroll, not a swipe
        return;
      }
      drag.locked = true;
      (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    }
    const x = Math.max(-drag.width, Math.min(0, drag.baseX + dx));
    swipe = { key: drag.row.key, x, dragging: true, armed: -x >= drag.width * SWIPE_COMMIT_RATIO };
  }

  function swipeEnd(e: PointerEvent, cancelled = false) {
    if (!drag || e.pointerId !== drag.pointerId) return;
    const d = drag;
    drag = null;
    if (!d.locked) return;
    suppressClickUntil = Date.now() + 350;
    const x = swipe?.key === d.row.key ? swipe.x : 0;
    if (!cancelled && -x >= d.width * SWIPE_COMMIT_RATIO) {
      runSwipeAction(d.row, swipeActionsFor(d.row)[0].id);
    } else if (-x >= d.openWidth / 2) {
      swipe = { key: d.row.key, x: -d.openWidth, dragging: false, armed: false };
    } else {
      swipe = null;
    }
  }

  /** Swallow the click a swipe ends with, and let a tap on an open row just close it. */
  function swipeClickGuard(e: MouseEvent, rowKey: string) {
    const onAction = e.target instanceof Element && e.target.closest('.swipe-actions');
    if (Date.now() < suppressClickUntil || (swipe?.key === rowKey && !onAction)) {
      e.preventDefault();
      e.stopPropagation();
      if (!swipe?.dragging) swipe = null;
    }
  }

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

  function clearSearch() {
    sharedSearchQuery = '';
    onSearch('');
    searchInputEl?.focus();
  }

  function startRename(projectId: string, s: SessionSummary) {
    editingKey = `${projectId}:${s.session_id}`;
    editingDraft = s.title || '';
    closeMenu();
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
      closeMenu();
      onDeleteSession(projectId, sessionId);
    } else {
      confirmingDeleteKey = key;
      closeMenu();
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
        onclick={() => onNewThreadInProject(scopeProjectId ?? activeProjectId)}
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
    {#if hubEnabled || (layout === 'inbox' && multiProject)}
      <div
        class="sidebar-quick-strip"
        data-split={hubEnabled && layout === 'inbox' && multiProject ? 'true' : undefined}
      >
        {#if hubEnabled}
          <button
            type="button"
            class="quick-work-btn"
            onclick={onQuickWork}
            title="Start a new chat"
          >
            <Icon name="sparkles" size={13} />
            <span>New chat</span>
            <span class="quick-work-sub">Chats</span>
          </button>
        {/if}

        {#if layout === 'inbox' && multiProject}
          <div class="scope-bar">
            <label for="{idPrefix}-project-scope" class="visually-hidden">Show threads from</label>
            <span class="scope-field">
              {#if scopeProject}
                <span
                  class="project-monogram row-monogram"
                  data-slot="project-monogram"
                  data-color={scopeProject.color}
                  aria-hidden="true"
                >
                  {scopeProject.is_scratch || scopeProject.id === SCRATCH_PROJECT_ID
                    ? '✦'
                    : makeMonogram(scopeProject.name)}
                </span>
              {:else}
                <span class="scope-icon" aria-hidden="true"><Icon name="layers" size={13} /></span>
              {/if}
              <select
                id="{idPrefix}-project-scope"
                class="scope-select"
                value={scopeProjectId ?? ''}
                onchange={(e) => (sharedScopeProjectId = e.currentTarget.value || null)}
              >
                <option value="">All projects</option>
                {#each orderedProjectIds as pid (pid)}
                  <option value={pid}>{projectsById.get(pid)?.name ?? pid}</option>
                {/each}
              </select>
              <span class="scope-chevron" aria-hidden="true"><Icon name="chevrons-up-down" size={12} /></span>
            </span>
            {#if scopeProject && hubEnabled && !scopeProject.is_primary && !scopeProject.is_scratch && scopeProject.id !== SCRATCH_PROJECT_ID}
              <button
                type="button"
                class="icon-btn"
                onclick={() => onRemoveProject(scopeProject.id)}
                aria-label="Remove {scopeProject.name} from sidebar"
                title="Remove project from sidebar"
              >
                <Icon name="x" size={13} />
              </button>
            {/if}
          </div>
        {/if}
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

    <nav class="session-list" aria-label="Projects and threads" onscroll={() => !swipe?.dragging && (swipe = null)}>
      {#snippet threadRow(row: SidebarRow, variant: 'folder' | 'card' | 'slim')}
        {@const s = row.session}
        {@const pid = row.projectId}
        {@const sid = s.session_id}
        {@const rowKey = row.key}
        {@const active = pid === activeProjectId && sid === activeThreadId}
        {@const confirming = confirmingDeleteKey === rowKey}
        {@const editing = editingKey === rowKey}
        {@const status = row.status}
        {@const title = s.title || 'New thread'}
        {@const proj = projectsById.get(pid)}
        <li
          class="session-row"
          data-thread-item=""
          data-variant={variant}
          data-section={row.section}
          data-active={active}
          data-status={status?.kind}
          data-receding={rowRecedes(status, active)}
          data-archived={Boolean(s.archived)}
          data-confirming={confirming}
          data-menu-open={actionMenuKey === rowKey}
          data-swiping={swipe?.key === rowKey ? (swipe.dragging ? 'drag' : 'open') : undefined}
          style:--swipe-x={swipe?.key === rowKey ? `${swipe.x}px` : null}
          onpointerdown={(e) => swipeStart(e, row)}
          onpointermove={swipeMove}
          onpointerup={(e) => swipeEnd(e)}
          onpointercancel={(e) => swipeEnd(e, true)}
          onclickcapture={(e) => swipeClickGuard(e, rowKey)}
          oncontextmenu={(e) => {
            if (editing || touchOnly) return;
            e.preventDefault();
            toggleMenu(rowKey);
          }}
        >
          {#if swipe?.key === rowKey && !editing}
            <!-- Mirrors the row menu for touch; assistive tech uses the menu button instead. -->
            <div
              class="swipe-actions"
              aria-hidden="true"
              style:inline-size="{Math.max(-swipe.x, 0)}px"
              data-armed={swipe.armed}
            >
              {#each swipeActionsFor(row) as action, i (action.id)}
                <button
                  type="button"
                  class="swipe-action"
                  data-primary={i === 0}
                  tabindex="-1"
                  onclick={() => runSwipeAction(row, action.id)}
                >
                  <span class="swipe-circle"><Icon name={action.icon} size={14} /></span>
                  <span class="swipe-label">{action.label}</span>
                </button>
              {/each}
            </div>
          {/if}
          {#if editing}
            <form
              class="rename-form"
              onsubmit={(e) => {
                e.preventDefault();
                commitRename(pid, sid);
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
                onblur={() => commitRename(pid, sid)}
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
                closeMenu();
                onSelectThread(pid, sid);
              }}
              ondblclick={() => startRename(pid, s)}
            >
              {#if variant !== 'folder' && proj}
                <span
                  class="project-monogram row-monogram"
                  data-slot="project-monogram"
                  data-color={proj.color}
                  title={proj.name}
                  aria-hidden="true"
                >
                  {proj.is_scratch || proj.id === SCRATCH_PROJECT_ID ? '✦' : makeMonogram(proj.name)}
                </span>
              {/if}
              <span class="session-title">{title}</span>
              {#if s.pinned}
                <span class="row-pin" title="Pinned" aria-hidden="true"><Icon name="pin" size={11} /></span>
              {/if}
              <span class="visually-hidden">
                {#if variant !== 'folder' && proj}, {proj.name}{/if}{#if status}, {status.label}{:else if row.section === 'snoozed'}, snoozed{:else if row.section === 'settled'}, settled{/if}
              </span>
            </button>

            {#if confirming}
              <div class="confirm-actions">
                <button type="button" class="confirm-del" onclick={() => requestDelete(pid, sid)}>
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
              <div class="row-trail">
                <!-- What the row says about itself: a status when there is one, else its age. -->
                <span class="row-meta">
                  {#if status?.kind === 'woke'}
                    <button
                      type="button"
                      class="row-status"
                      data-kind="woke"
                      title="Woke from snooze. Dismiss"
                      aria-label="Dismiss woke notice for {title}"
                      onclick={() => onMarkVisited(pid, sid)}
                    >
                      <Icon name={status.icon} size={13} />
                      <span>{status.label}</span>
                    </button>
                  {:else if status?.kind === 'working'}
                    <span class="row-status" data-kind="working" title="Working" aria-hidden="true">
                      <Icon name={status.icon} size={13} />
                      <span>{workingDuration(getRunStartedAt(pid, sid), workNow) || status.label}</span>
                    </span>
                  {:else if status}
                    <span class="row-status" data-kind={status.kind} aria-hidden="true">
                      <Icon name={status.icon} size={13} />
                      <span>{status.label}</span>
                    </span>
                  {:else if row.section === 'snoozed'}
                    <span class="row-status" data-kind="snoozed" title="Snoozed" aria-hidden="true">
                      <Icon name="alarm-clock" size={12} />
                      <span>{snoozeRemaining(s.snoozed_until, lifecycleNow)}</span>
                    </span>
                  {:else}
                    <span class="session-time">
                      {compactAge(row.section === 'settled' ? (s.settled_at ?? s.updated_at) : s.updated_at, lifecycleNow)}
                    </span>
                  {/if}
                </span>
                <!-- One-tap triage; on pointer devices it takes the place of the age on hover. -->
                <span class="row-quick">
                  {#if row.section === 'settled'}
                    <button
                      type="button"
                      class="icon-btn row-quick-btn"
                      title="Un-settle thread"
                      aria-label="Un-settle {title}"
                      onclick={() => onUnsettle(pid, sid)}
                    >
                      <Icon name="undo-2" size={14} />
                    </button>
                  {:else if row.section === 'snoozed'}
                    <button
                      type="button"
                      class="icon-btn row-quick-btn"
                      title="Wake thread now"
                      aria-label="Wake {title} now"
                      onclick={() => onWake(pid, sid)}
                    >
                      <Icon name="alarm-clock-off" size={14} />
                    </button>
                  {:else if canTriage(row.live)}
                    <button
                      type="button"
                      class="icon-btn row-quick-btn"
                      title="Snooze thread"
                      aria-label="Snooze {title}"
                      aria-expanded={actionMenuKey === rowKey && actionMenuMode === 'snooze'}
                      onclick={() => toggleMenu(rowKey, 'snooze')}
                    >
                      <Icon name="clock" size={14} />
                    </button>
                    <button
                      type="button"
                      class="icon-btn row-quick-btn"
                      title="Settle thread"
                      aria-label="Settle {title}"
                      onclick={() => {
                        closeMenu();
                        onSettle(pid, sid);
                      }}
                    >
                      <Icon name="check" size={14} />
                    </button>
                  {/if}
                </span>
                <button
                  type="button"
                  class="icon-btn thread-actions-toggle"
                  aria-label="Thread actions for {title}"
                  aria-expanded={actionMenuKey === rowKey && actionMenuMode === 'actions'}
                  onclick={() => toggleMenu(rowKey)}
                >
                  <Icon name="ellipsis" size={14} />
                </button>
              </div>

              {#if actionMenuKey === rowKey && actionMenuMode === 'snooze'}
                <div class="row-actions snooze-list" role="group" aria-label="Snooze until" use:revealInList>
                  <span class="menu-heading" aria-hidden="true">Snooze until</span>
                  {#if customSnooze === null}
                    {#each snoozeOptions(new Date(lifecycleNow)) as opt (opt.id)}
                      <button
                        type="button"
                        class="row-action-btn snooze-option"
                        onclick={() => {
                          closeMenu();
                          onSnooze(pid, sid, opt.until);
                        }}
                      >
                        <span>{opt.label}</span>
                        <span class="snooze-when">{opt.when}</span>
                      </button>
                    {/each}
                    <button
                      type="button"
                      class="row-action-btn snooze-option"
                      onclick={() => {
                        customSnooze = toLocalInputValue(new Date(Date.now() + 3_600_000));
                        customSnoozeInvalid = false;
                      }}
                    >
                      <span>Custom…</span>
                    </button>
                  {:else}
                    <form
                      class="custom-snooze"
                      onsubmit={(e) => {
                        e.preventDefault();
                        submitCustomSnooze(pid, sid);
                      }}
                    >
                      <input
                        type="datetime-local"
                        class="custom-snooze-input"
                        aria-label="Snooze until"
                        aria-invalid={customSnoozeInvalid}
                        min={toLocalInputValue(new Date(lifecycleNow))}
                        bind:value={customSnooze}
                        oninput={() => (customSnoozeInvalid = false)}
                      />
                      {#if customSnoozeInvalid}
                        <p class="custom-snooze-error" role="alert">Pick a time in the future.</p>
                      {/if}
                      <div class="custom-snooze-buttons">
                        <button type="button" class="row-action-btn" onclick={() => (customSnooze = null)}>
                          Back
                        </button>
                        <button type="submit" class="row-action-btn custom-snooze-submit">Snooze</button>
                      </div>
                    </form>
                  {/if}
                </div>
              {:else if actionMenuKey === rowKey}
                <div class="row-actions" role="group" aria-label="Thread actions" use:revealInList>
                  <button
                    type="button"
                    class="row-action-btn"
                    onclick={() => {
                      closeMenu();
                      onTogglePin(pid, sid);
                    }}
                  >
                    <Icon name={s.pinned ? 'pin-off' : 'pin'} size={12} />
                    <span>{s.pinned ? 'Unpin' : 'Pin'}</span>
                  </button>
                  {#if row.section === 'settled'}
                    <button
                      type="button"
                      class="row-action-btn"
                      onclick={() => {
                        closeMenu();
                        onUnsettle(pid, sid);
                      }}
                    >
                      <Icon name="undo-2" size={12} />
                      <span>Un-settle</span>
                    </button>
                  {:else if canTriage(row.live)}
                    <button
                      type="button"
                      class="row-action-btn"
                      onclick={() => {
                        closeMenu();
                        onSettle(pid, sid);
                      }}
                    >
                      <Icon name="circle-check" size={12} />
                      <span>Settle</span>
                    </button>
                  {/if}
                  {#if row.section === 'snoozed'}
                    <button
                      type="button"
                      class="row-action-btn"
                      onclick={() => {
                        closeMenu();
                        onWake(pid, sid);
                      }}
                    >
                      <Icon name="alarm-clock-off" size={12} />
                      <span>Wake</span>
                    </button>
                  {:else if canTriage(row.live)}
                    <button type="button" class="row-action-btn" onclick={() => (actionMenuMode = 'snooze')}>
                      <Icon name="clock" size={12} />
                      <span>Snooze…</span>
                    </button>
                  {/if}
                  <button type="button" class="row-action-btn" onclick={() => startRename(pid, s)}>
                    <Icon name="pencil" size={12} />
                    <span>Rename</span>
                  </button>
                  {#if canMarkUnread(row)}
                    <button
                      type="button"
                      class="row-action-btn"
                      onclick={() => {
                        closeMenu();
                        onMarkUnread(pid, sid);
                      }}
                    >
                      <Icon name="mail-open" size={12} />
                      <span>Mark unread</span>
                    </button>
                  {/if}
                  <button
                    type="button"
                    class="row-action-btn"
                    onclick={() => {
                      closeMenu();
                      onToggleArchive(pid, sid);
                    }}
                  >
                    <Icon name="archive" size={12} />
                    <span>{s.archived ? 'Restore' : 'Archive'}</span>
                  </button>
                  <button
                    type="button"
                    class="row-action-btn"
                    data-tone="danger"
                    onclick={() => requestDelete(pid, sid)}
                  >
                    <Icon name="trash-2" size={12} />
                    <span>Delete</span>
                  </button>
                </div>
              {/if}
            {/if}
          {/if}
        </li>
      {/snippet}

      {#snippet shelf(kind: Shelf, label: string, rows: SidebarRow[])}
        {@const expanded = shelfExpanded[kind] || searching}
        {@const shown = shelfRows(kind, rows)}
        <section class="shelf" data-shelf={kind}>
          <button
            type="button"
            class="shelf-header"
            aria-expanded={expanded}
            disabled={searching}
            onclick={() => toggleShelf(kind)}
          >
            <span class="shelf-label">{label}</span>
            <span class="shelf-count">{rows.length}</span>
            <span class="shelf-chevron" data-expanded={expanded} aria-hidden="true">
              <Icon name="chevron-down" size={12} />
            </span>
          </button>
          {#if shown.length > 0}
            <ul class="thread-ul shelf-ul">
              {#each shown as row (row.key)}
                {@render threadRow(row, kind === 'working' ? (multiProject ? 'card' : 'folder') : 'slim')}
              {/each}
            </ul>
          {/if}
          {#if kind === 'settled' && expanded && !searching && rows.length > shown.length}
            <button
              type="button"
              class="shelf-more"
              onclick={() => (settledVisibleCount += SETTLED_PAGE_STEP)}
            >
              Show {Math.min(SETTLED_PAGE_STEP, rows.length - shown.length)} more
            </button>
          {/if}
        </section>
      {/snippet}

      {#snippet projectSection(proj: ProjectInfo, isScratch: boolean)}
        {@const collapsed = Boolean(collapsedProjects[proj.id])}
        {@const threads = model.active[proj.id] ?? []}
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
              <span class="project-monogram" data-slot="project-monogram" data-color={proj.color} aria-hidden="true">
                {#if isScratch}✦{:else if proj.mode === 'chat'}<Icon name="message-circle-question" size={12} />{:else}{makeMonogram(proj.name)}{/if}
              </span>
              <span class="project-title">{proj.name}</span>
              {#if !isScratch && proj.mode !== 'chat' && proj.git_branch}
                <span class="project-branch" title={proj.git_branch}>{proj.git_branch}</span>
              {/if}
              {#if badge.attention > 0}
                <span class="proj-badge attention" title="{badge.attention} needing attention">
                  {badge.attention}
                </span>
              {:else if badge.running > 0}
                <span class="proj-badge running" title="{badge.running} working">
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
                  : searching
                    ? 'No matches.'
                    : (projectSessions[proj.id] ?? []).some((s) => showArchived || !s.archived)
                      ? 'Nothing active.'
                      : isScratch
                        ? 'No scratch threads yet.'
                        : 'No saved threads yet.'}
              </p>
            {:else}
              <ul class="thread-ul">
                {#each threads as row (row.key)}
                  {@render threadRow(row, 'folder')}
                {/each}
              </ul>
            {/if}
          {/if}
        </section>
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

    <div class="sidebar-footer">
      {#if undo}
        <div class="undo-notice" role="status">
          <span>{undo.label}</span>
          <button type="button" class="undo-btn" onclick={onUndo}>Undo</button>
        </div>
      {/if}
      <div class="footer-actions" data-auth-required={authRequired || undefined}>
        {#if hubEnabled}
          <button type="button" class="footer-row" onclick={onAddProject}>
            <Icon name="folder-plus" size={14} />
            <span>Add project…</span>
          </button>
        {/if}
        <button
          type="button"
          class="footer-row footer-settings-btn"
          data-attention={authRequired}
          onclick={onOpenSettings}
        >
          <Icon name={authRequired ? 'key-round' : 'settings'} size={14} />
          <span>{authRequired ? 'Sign in with token' : 'Settings'}</span>
        </button>
      </div>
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
    min-block-size: 2.5rem;
    padding: var(--sp-1h) var(--sp-2) var(--sp-1) var(--sp-3);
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

  .sidebar-quick-strip {
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    padding: 0 var(--sp-2) var(--sp-1h);
    flex-shrink: 0;
  }

  .quick-work-btn {
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    flex: 1;
    min-inline-size: 0;
    min-block-size: max(1.85rem, var(--target-size));
    padding-inline: var(--sp-2h);
    box-sizing: border-box;
    border-radius: var(--r-md);
    border: 1px solid var(--border-faint);
    background: var(--surface);
    color: var(--text);
    font-size: var(--text-xs);
    font-weight: 500;
    white-space: nowrap;
    cursor: pointer;
    transition:
      background-color var(--dur-1) var(--ease-out),
      border-color var(--dur-1) var(--ease-out);
  }

  .sidebar-quick-strip[data-split='true'] .quick-work-btn {
    flex: 0 0 auto;
    padding-inline: var(--sp-2);
  }

  .sidebar-quick-strip[data-split='true'] .quick-work-sub {
    display: none;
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
    padding: 0 var(--sp-2) var(--sp-1h);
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
    color: var(--accent-text);
    border: 1px solid color-mix(in oklab, currentColor 22%, transparent);
    display: grid;
    place-items: center;
    font-size: 0.6rem;
    font-weight: 700;
    letter-spacing: -0.02em;
    flex-shrink: 0;
  }

  .project-monogram[data-color='blue'] {
    background: color-mix(in oklab, light-dark(#2563eb, #60a5fa) 16%, transparent);
    color: light-dark(#1d4ed8, #93c5fd);
  }
  .project-monogram[data-color='amber'] {
    background: color-mix(in oklab, light-dark(#d97706, #fbbf24) 16%, transparent);
    color: light-dark(#b45309, #fcd34d);
  }
  .project-monogram[data-color='emerald'] {
    background: color-mix(in oklab, light-dark(#059669, #34d399) 16%, transparent);
    color: light-dark(#047857, #6ee7b7);
  }
  .project-monogram[data-color='violet'] {
    background: color-mix(in oklab, light-dark(#7c3aed, #a78bfa) 16%, transparent);
    color: light-dark(#6d28d9, #c4b5fd);
  }
  .project-monogram[data-color='rose'] {
    background: color-mix(in oklab, light-dark(#e11d48, #fb7185) 16%, transparent);
    color: light-dark(#be123c, #fda4af);
  }
  .project-monogram[data-color='cyan'] {
    background: color-mix(in oklab, light-dark(#0891b2, #22d3ee) 16%, transparent);
    color: light-dark(#0e7490, #67e8f9);
  }
  .project-monogram[data-color='orange'] {
    background: color-mix(in oklab, light-dark(#ea580c, #fb923c) 16%, transparent);
    color: light-dark(#c2410c, #fdba74);
  }
  .project-monogram[data-color='indigo'] {
    background: color-mix(in oklab, light-dark(#4f46e5, #818cf8) 16%, transparent);
    color: light-dark(#4338ca, #a5b4fc);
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

  .pinned-ul,
  .inbox-ul,
  .shelf-ul {
    padding-inline-start: 0;
  }

  .scope-bar {
    display: flex;
    align-items: center;
    gap: var(--sp-1);
    flex: 1;
    min-inline-size: 0;
  }

  .scope-field {
    position: relative;
    flex: 1;
    min-inline-size: 0;
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    min-block-size: max(1.85rem, var(--target-size));
    padding-inline: var(--sp-2);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface);
    color: var(--text-muted);
  }

  @media (hover: hover) {
    .scope-field:hover {
      background: var(--sidebar-row-hover);
      color: var(--text);
    }
  }

  .scope-field:has(.scope-select:focus-visible) {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
  }

  .scope-icon,
  .scope-chevron {
    display: inline-grid;
    place-items: center;
    flex-shrink: 0;
    color: var(--icon-muted);
  }

  .scope-chevron {
    margin-inline-start: auto;
  }

  /* The native select covers the whole field so it opens the platform picker anywhere you tap. */
  .scope-select {
    appearance: none;
    position: absolute;
    inset: 0;
    inline-size: 100%;
    padding-inline: calc(var(--sp-2) + 1.05rem + var(--sp-1h)) 1.5rem;
    border: 0;
    background: transparent;
    color: inherit;
    font: inherit;
    font-size: var(--text-xs);
    font-weight: 500;
    text-overflow: ellipsis;
    cursor: pointer;
    outline: none;
  }

  @media (pointer: coarse) {
    .scope-select {
      font-size: var(--text-sm);
    }
  }

  /* Swipe a row left on touch to reveal its triage actions; a long swipe runs the first. */
  .session-row[data-swiping] {
    overflow: hidden;
  }

  .session-row[data-swiping] > .session-btn,
  .session-row[data-swiping] > .row-trail {
    transform: translateX(var(--swipe-x, 0));
  }

  .session-row[data-swiping='open'] > .session-btn,
  .session-row[data-swiping='open'] > .row-trail {
    transition: transform var(--dur-2) var(--ease-out);
  }

  @media (pointer: coarse) {
    .session-row {
      touch-action: pan-y;
    }
  }

  .swipe-actions {
    position: absolute;
    inset-block-start: 0;
    inset-inline-end: 0;
    block-size: var(--h-row);
    display: flex;
    justify-content: flex-end;
    overflow: hidden;
  }

  .swipe-action {
    all: unset;
    flex: 0 0 60px;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 1px;
    cursor: pointer;
    color: var(--text-muted);
    -webkit-tap-highlight-color: transparent;
  }

  /* Past the commit point the first action takes the whole strip: letting go runs it. */
  .swipe-actions[data-armed='true'] .swipe-action[data-primary='true'] {
    flex: 1 1 auto;
  }

  .swipe-actions[data-armed='true'] .swipe-action:not([data-primary='true']) {
    display: none;
  }

  .swipe-circle {
    display: grid;
    place-items: center;
    inline-size: 1.75rem;
    block-size: 1.75rem;
    border-radius: var(--r-full);
    background: var(--wash-press);
    color: var(--text);
  }

  .swipe-action[data-primary='true'] .swipe-circle {
    background: var(--accent);
    color: var(--accent-ink);
  }

  .swipe-label {
    font-size: 0.625rem;
    font-weight: 500;
    line-height: 1;
  }

  .custom-snooze {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
    padding: var(--sp-1);
  }

  .custom-snooze-input {
    inline-size: 100%;
    min-inline-size: 0;
    min-block-size: max(1.75rem, var(--target-size));
    padding-inline: var(--sp-2);
    border-radius: var(--r-sm);
    border: 1px solid var(--border);
    background: var(--canvas);
    color: var(--text);
    font: inherit;
    font-size: var(--text-xs);
    box-sizing: border-box;
  }

  .custom-snooze-input:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: 1px;
  }

  .custom-snooze-input[aria-invalid='true'] {
    border-color: var(--err);
  }

  .custom-snooze-error {
    margin: 0;
    font-size: var(--text-2xs);
    color: var(--err-text);
  }

  .custom-snooze-buttons {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: var(--sp-1);
  }

  .row-action-btn.custom-snooze-submit {
    background: var(--accent);
    color: var(--accent-ink);
  }

  @media (hover: hover) {
    .row-action-btn.custom-snooze-submit:hover {
      background: color-mix(in oklab, var(--accent) 88%, var(--ink));
      color: var(--accent-ink);
    }
  }

  @media (pointer: coarse) {
    /* 16px keeps iOS from zooming the page when the field takes focus. */
    .custom-snooze-input {
      font-size: 1rem;
    }
  }

  .session-row {
    position: relative;
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    gap: var(--sp-1);
    min-block-size: var(--h-row);
    padding-inline: var(--sp-2) var(--sp-1);
    border-radius: var(--r-md);
    color: var(--text-muted);
    transition:
      background-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out),
      opacity var(--dur-1) var(--ease-out);
  }

  .session-row[data-archived='true'] {
    opacity: 0.78;
  }

  /* Threads that want the user read at full strength; working ones step back. */
  .session-row[data-status='approval'],
  .session-row[data-status='input'],
  .session-row[data-status='failed'],
  .session-row[data-status='woke'],
  .session-row[data-status='done'] {
    color: var(--text);
  }

  .session-row[data-receding='true'] {
    opacity: 0.7;
  }

  .session-row[data-receding='true'] .session-title {
    font-weight: 400;
  }

  .session-row[data-variant='slim'] {
    color: var(--text-faint);
  }

  @media (hover: hover) {
    .session-row:hover {
      background: var(--sidebar-row-hover);
      color: var(--text);
      opacity: 1;
    }
  }

  .session-row:has(.session-btn:active) {
    background: var(--sidebar-row-active);
    color: var(--text);
  }

  .session-row[data-active='true'] {
    background: var(--sidebar-row-selected);
    color: var(--text);
    opacity: 1;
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
    font-size: var(--text-sm);
    font-weight: 500;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .row-monogram {
    inline-size: 1.05rem;
    block-size: 1.05rem;
    font-size: 0.56rem;
  }

  .session-row[data-variant='slim'] .row-monogram {
    opacity: 0.45;
    filter: grayscale(1);
  }

  .session-row[data-variant='slim'][data-active='true'] .row-monogram {
    opacity: 1;
    filter: none;
  }

  @media (hover: hover) {
    .session-row[data-variant='slim']:hover .row-monogram {
      opacity: 1;
      filter: none;
    }
  }

  .row-pin {
    display: inline-grid;
    place-items: center;
    flex-shrink: 0;
    color: var(--text-faint);
  }

  .row-trail {
    display: flex;
    align-items: center;
    gap: 1px;
    min-inline-size: 0;
  }

  .row-meta {
    display: inline-flex;
    align-items: center;
    padding-inline: var(--sp-1) 2px;
  }

  .row-status {
    all: unset;
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1);
    font-size: var(--text-2xs);
    font-weight: 600;
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
  }

  .row-status[data-kind='working'] {
    color: var(--status-working);
  }

  .row-status[data-kind='working'] :global(svg) {
    animation: ara-spin 3s linear infinite;
  }

  .row-status[data-kind='approval'],
  .row-status[data-kind='woke'] {
    color: var(--warn-text);
  }

  .row-status[data-kind='input'] {
    color: var(--status-input);
  }

  .row-status[data-kind='failed'] {
    color: var(--err-text);
  }

  .row-status[data-kind='done'] {
    color: var(--status-done);
  }

  .row-status[data-kind='snoozed'] {
    color: var(--text-muted);
    font-weight: 500;
  }

  button.row-status {
    cursor: pointer;
    min-block-size: var(--target-size);
    border-radius: var(--r-sm);
  }

  button.row-status:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: 1px;
  }

  .session-time {
    font-size: var(--text-2xs);
    color: var(--text-faint);
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
  }

  .row-quick {
    display: none;
    align-items: center;
    gap: 1px;
  }

  .row-quick-btn,
  .thread-actions-toggle {
    color: var(--text-muted);
  }

  /* Pointer devices: the row shows its status or age at rest and swaps it for triage
     buttons on hover or keyboard focus. Touch keeps the status and one menu button. */
  @media (hover: hover) and (pointer: fine) {
    .thread-actions-toggle {
      display: none;
    }

    .session-row:hover .row-quick,
    .session-row:focus-within .row-quick,
    .session-row[data-menu-open='true'] .row-quick {
      display: inline-flex;
    }

    .session-row:hover .thread-actions-toggle,
    .session-row:focus-within .thread-actions-toggle,
    .session-row[data-menu-open='true'] .thread-actions-toggle {
      display: inline-grid;
    }

    .session-row:hover .row-meta:not(:has(button)),
    .session-row:focus-within .row-meta:not(:has(button)),
    .session-row[data-menu-open='true'] .row-meta:not(:has(button)) {
      display: none;
    }

    .row-quick-btn,
    .thread-actions-toggle {
      inline-size: 1.5rem;
      block-size: 1.5rem;
    }
  }

  @media (pointer: coarse) {
    .session-title {
      font-size: var(--text-md);
    }

    .row-status,
    .session-time {
      font-size: var(--text-xs);
    }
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

  .row-actions.snooze-list {
    grid-template-columns: minmax(0, 1fr);
    gap: 1px;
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

  .menu-heading {
    padding: var(--sp-1) var(--sp-2) 0;
    font-size: var(--text-2xs);
    font-weight: 500;
    color: var(--text-muted);
  }

  .row-action-btn.snooze-option {
    justify-content: space-between;
    font-size: var(--text-xs);
    color: var(--text);
  }

  .snooze-when {
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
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

  @media (pointer: coarse) {
    .row-action-btn {
      font-size: var(--text-xs);
    }

    .row-action-btn.snooze-option {
      font-size: var(--text-base);
    }
  }

  /* Snoozed and Settled sit at the foot of the list, out of the way of the inbox. */
  .shelves {
    margin-block-start: auto;
    padding-block-start: var(--sp-2);
    display: flex;
    flex-direction: column;
    gap: 2px;
  }

  .shelf {
    display: flex;
    flex-direction: column;
    gap: 1px;
  }

  .shelf-header {
    all: unset;
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    min-block-size: var(--h-row);
    padding-inline: var(--sp-2);
    border-radius: var(--r-md);
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--text-muted);
    cursor: pointer;
    box-sizing: border-box;
  }

  .shelf-header:disabled {
    cursor: default;
  }

  @media (hover: hover) {
    .shelf-header:not(:disabled):hover {
      background: var(--sidebar-row-hover);
      color: var(--text);
    }
  }

  .shelf-header:not(:disabled):active {
    background: var(--sidebar-row-active);
  }

  .shelf-header:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
  }

  .shelf-count {
    color: var(--text-faint);
    font-variant-numeric: tabular-nums;
  }

  .shelf-chevron {
    display: inline-grid;
    place-items: center;
    margin-inline-start: auto;
    color: var(--icon-muted);
    transition: rotate var(--dur-1) var(--ease-out);
  }

  .shelf-chevron[data-expanded='false'] {
    rotate: -90deg;
  }

  .shelf-more {
    all: unset;
    display: flex;
    align-items: center;
    min-block-size: var(--h-row);
    padding-inline: var(--sp-2);
    border-radius: var(--r-md);
    font-size: var(--text-xs);
    color: var(--text-muted);
    cursor: pointer;
    box-sizing: border-box;
  }

  @media (hover: hover) {
    .shelf-more:hover {
      background: var(--sidebar-row-hover);
      color: var(--text);
    }
  }

  .shelf-more:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
  }

  @media (pointer: coarse) {
    .shelf-header,
    .shelf-more {
      font-size: var(--text-sm);
    }
  }

  .undo-notice {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    min-block-size: var(--h-control-sm);
    padding-inline: var(--sp-2);
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  @starting-style {
    .undo-notice {
      opacity: 0;
    }
  }

  .undo-notice {
    transition: opacity var(--dur-2) var(--ease-out);
  }

  .undo-btn {
    all: unset;
    display: inline-flex;
    align-items: center;
    min-block-size: var(--target-size);
    padding-inline: var(--sp-2);
    border-radius: var(--r-sm);
    font-weight: 600;
    color: var(--accent-text);
    cursor: pointer;
  }

  @media (hover: hover) {
    .undo-btn:hover {
      background: var(--wash-hover);
    }
  }

  .undo-btn:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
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
    padding: var(--sp-1) var(--sp-2);
    display: flex;
    flex-direction: column;
    gap: 2px;
    flex-shrink: 0;
  }

  .footer-actions {
    display: flex;
    align-items: center;
    gap: var(--sp-1);
  }

  .footer-actions[data-auth-required='true'] {
    flex-direction: column;
    align-items: stretch;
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
    gap: var(--sp-1h);
    flex: 1;
    min-inline-size: 0;
    min-block-size: max(1.85rem, var(--target-size));
    padding-inline: var(--sp-2);
    border-radius: var(--r-md);
    font-size: var(--text-xs);
    color: var(--text-muted);
    white-space: nowrap;
    cursor: pointer;
    box-sizing: border-box;
    transition:
      background-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  .footer-settings-btn {
    flex: 0 0 auto;
  }

  .footer-actions[data-auth-required='true'] .footer-settings-btn {
    flex: 1;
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

</style>
