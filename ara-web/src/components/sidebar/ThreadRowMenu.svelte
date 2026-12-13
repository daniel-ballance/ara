<script lang="ts">
  import Icon from '../Icon.svelte';
  import { canTriage, snoozeOptions, toLocalInputValue, type SidebarRow } from '../../lib/threadLifecycle';
  import type { SessionSummary } from '../../lib/types';

  type ThreadAction = (projectId: string, sessionId: string) => void;

  interface Props {
    row: SidebarRow;
    actionMenuMode: 'actions' | 'snooze';
    customSnooze: string | null;
    customSnoozeInvalid: boolean;
    lifecycleNow: number;
    closeMenu: () => void;
    onSnooze: (projectId: string, sessionId: string, until: string) => void;
    submitCustomSnooze: ThreadAction;
    onTogglePin: ThreadAction;
    onUnsettle: ThreadAction;
    onSettle: ThreadAction;
    onWake: ThreadAction;
    startRename: (projectId: string, summary: SessionSummary) => void;
    canMarkUnread: (row: SidebarRow) => boolean;
    onMarkUnread: ThreadAction;
    onToggleArchive: ThreadAction;
    requestDelete: ThreadAction;
  }

  let {
    row, actionMenuMode = $bindable(), customSnooze = $bindable(), customSnoozeInvalid = $bindable(),
    lifecycleNow, closeMenu, onSnooze, submitCustomSnooze, onTogglePin, onUnsettle, onSettle,
    onWake, startRename, canMarkUnread, onMarkUnread, onToggleArchive, requestDelete,
  }: Props = $props();

  const s = $derived(row.session);
  const pid = $derived(row.projectId);
  const sid = $derived(s.session_id);

  function revealInList(node: HTMLElement) {
    node.scrollIntoView({ block: 'nearest' });
  }
</script>

{#if actionMenuMode === 'snooze'}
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
{:else}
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
      disabled={!canTriage(row.live)}
      onclick={() => requestDelete(pid, sid)}
    >
      <Icon name="trash-2" size={12} />
      <span>{canTriage(row.live) ? 'Delete…' : 'Stop the turn to delete'}</span>
    </button>
  </div>
{/if}

<style>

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
    .custom-snooze-input {
      font-size: 1rem;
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
</style>
