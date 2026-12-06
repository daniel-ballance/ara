<script lang="ts">
  import Icon from '../Icon.svelte';
  import ThreadRename from './ThreadRename.svelte';
  import ThreadSwipeActions from './ThreadSwipeActions.svelte';
  import LazyMount from '../LazyMount.svelte';
  import { lazyThreadRowMenu } from '../../lib/lazyComponents';
  import { canTriage, compactAge, rowRecedes, snoozeRemaining, workingDuration, type SidebarRow } from '../../lib/threadLifecycle';
  import { swipeActionsFor, type createThreadSwipe, type SwipeState } from '../../lib/threadSwipe';
  import { makeMonogram } from '../../lib/format';
  import type { ProjectInfo, SessionSummary } from '../../lib/types';
  import { SCRATCH_PROJECT_ID } from '../../lib/state.svelte';

  interface Props {
    row: SidebarRow;
    variant: 'folder' | 'card' | 'slim';
    activeProjectId: string;
    activeThreadId: string;
    proj?: ProjectInfo;
    actionMenuKey: string | null;
    actionMenuMode: 'actions' | 'snooze';
    confirmingDeleteKey: string | null;
    editingKey: string | null;
    editingDraft: string;
    customSnooze: string | null;
    customSnoozeInvalid: boolean;
    swipe: SwipeState | null;
    touchOnly: boolean;
    workNow: number;
    lifecycleNow: number;
    getRunStartedAt: (projectId: string, threadId: string) => string | null;
    toggleMenu: (rowKey: string, mode?: 'actions' | 'snooze') => void;
    closeMenu: () => void;
    swipeHandlers: ReturnType<typeof createThreadSwipe>;
    commitRename: (projectId: string, sessionId: string) => void;
    startRename: (projectId: string, summary: SessionSummary) => void;
    cancelRename: () => void;
    requestDelete: (projectId: string, sessionId: string) => void;
    onSelectThread: (projectId: string, sessionId: string) => void;
    onMarkVisited: (projectId: string, sessionId: string) => void;
    onSettle: (projectId: string, sessionId: string) => void;
    onUnsettle: (projectId: string, sessionId: string) => void;
    onWake: (projectId: string, sessionId: string) => void;
    onSnooze: (projectId: string, sessionId: string, until: string) => void;
    onTogglePin: (projectId: string, sessionId: string) => void;
    canMarkUnread: (row: SidebarRow) => boolean;
    onMarkUnread: (projectId: string, sessionId: string) => void;
    onToggleArchive: (projectId: string, sessionId: string) => void;
    submitCustomSnooze: (projectId: string, sessionId: string) => void;
  }

  let {
    row, variant, activeProjectId, activeThreadId, proj, actionMenuKey,
    actionMenuMode = $bindable(), confirmingDeleteKey = $bindable(),
    editingKey, editingDraft = $bindable(), customSnooze = $bindable(),
    customSnoozeInvalid = $bindable(), swipe, touchOnly, workNow, lifecycleNow,
    getRunStartedAt, toggleMenu, closeMenu, swipeHandlers, commitRename, startRename, cancelRename, requestDelete,
    onSelectThread, onMarkVisited, onSettle, onUnsettle, onWake, onSnooze,
    onTogglePin, canMarkUnread, onMarkUnread, onToggleArchive, submitCustomSnooze,
  }: Props = $props();

  const s = $derived(row.session);
  const pid = $derived(row.projectId);
  const sid = $derived(s.session_id);
  const rowKey = $derived(row.key);
  const active = $derived(pid === activeProjectId && sid === activeThreadId);
  const confirming = $derived(confirmingDeleteKey === rowKey);
  const editing = $derived(editingKey === rowKey);
  const status = $derived(row.status);
  const title = $derived(s.title || 'New thread');

  /** Fetch the lazy actions menu while the pointer/focus is on its toggle, so opening is instant. */
  function warmMenu() {
    lazyThreadRowMenu.load().catch(() => {});
  }

</script>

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
  onpointerdown={(e) => swipeHandlers.swipeStart(e, row)}
  onpointermove={swipeHandlers.swipeMove}
  onpointerup={(e) => swipeHandlers.swipeEnd(e)}
  onpointercancel={(e) => swipeHandlers.swipeEnd(e, true)}
  onclickcapture={(e) => swipeHandlers.swipeClickGuard(e, rowKey)}
  oncontextmenu={(e) => {
    if (editing || touchOnly) return;
    e.preventDefault();
    toggleMenu(rowKey);
  }}
>
  {#if swipe?.key === rowKey && !editing}
    <ThreadSwipeActions {swipe} actions={swipeActionsFor(row)} onAction={(id) => swipeHandlers.runSwipeAction(row, id)} />
  {/if}
  {#if editing}
    <ThreadRename bind:editingDraft onCommit={() => commitRename(pid, sid)} onCancel={cancelRename} />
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
          onpointerenter={warmMenu}
          onfocus={warmMenu}
          onclick={() => toggleMenu(rowKey)}
        >
          <Icon name="ellipsis" size={14} />
        </button>
      </div>

      {#if actionMenuKey === rowKey}
        <LazyMount component={lazyThreadRowMenu}>
          {#snippet children(ThreadRowMenu)}
            <ThreadRowMenu
              {row} bind:actionMenuMode bind:customSnooze bind:customSnoozeInvalid
              {lifecycleNow} {closeMenu} {onSnooze} {submitCustomSnooze}
              {onTogglePin} {onUnsettle} {onSettle} {onWake} {startRename}
              {canMarkUnread} {onMarkUnread} {onToggleArchive} {requestDelete}
            />
          {/snippet}
        </LazyMount>
      {/if}
    {/if}
  {/if}
</li>

<style>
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

  /* Past the commit point the first action takes the whole strip: letting go runs it. */

  @media (pointer: coarse) {
    /* 16px keeps iOS from zooming the page when the field takes focus. */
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

  .icon-btn.xs {
    inline-size: 1.4rem;
    block-size: 1.4rem;
  }

  /* Explicit Cancel / Save only where there is no Escape key or hover. */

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

  @keyframes ara-spin {
    to {
      transform: rotate(360deg);
    }
  }
</style>
