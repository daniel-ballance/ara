<script lang="ts">
  import type { IconName } from '../lib/icons';
  import { canTriage, compactAge, isSnoozed, snoozeRemaining, wokeAt } from '../lib/threadLifecycle';
  import type { SessionSummary, ThreadStatus } from '../lib/types';
  import Icon from './Icon.svelte';

  // One quiet line above the composer saying why the open thread is out of the inbox,
  // with the single action that brings it back.
  interface Props {
    summary: SessionSummary | undefined;
    live: ThreadStatus;
    now: number;
    /** True when the sidebar files this thread under Settled (explicitly or by inactivity). */
    settled: boolean;
    onWake: () => void;
    onUnsettle: () => void;
    onDismissWoke: () => void;
  }

  let { summary, live, now, settled, onWake, onUnsettle, onDismissWoke }: Props = $props();

  const line = $derived.by((): {
    kind: 'snoozed' | 'settled' | 'woke';
    icon: IconName;
    text: string;
    action: string;
    run: () => void;
  } | null => {
    if (!summary) return null;
    if (isSnoozed(summary, live, now)) {
      return {
        kind: 'snoozed',
        icon: 'alarm-clock',
        text: `Snoozed, ${snoozeRemaining(summary.snoozed_until, now)} left`,
        action: 'Wake now',
        run: onWake,
      };
    }
    if (settled) {
      const age = summary.settled_at ? compactAge(summary.settled_at, now) : '';
      const when = age === 'now' ? ' just now' : age ? ` ${age} ago` : '';
      return {
        kind: 'settled',
        icon: 'circle-check',
        text: `Settled${when}`,
        action: 'Un-settle',
        run: onUnsettle,
      };
    }
    if (canTriage(live) && wokeAt(summary, now) !== null) {
      return {
        kind: 'woke',
        icon: 'bell',
        text: 'Woke from snooze',
        action: 'Dismiss',
        run: onDismissWoke,
      };
    }
    return null;
  });
</script>

{#if line}
  <div class="thread-status-line" data-kind={line.kind} role="status">
    <span class="status-icon" aria-hidden="true">
      <Icon name={line.icon} size={13} />
    </span>
    <span class="status-text">{line.text}</span>
    <button type="button" class="status-action" onclick={line.run}>{line.action}</button>
  </div>
{/if}

<style>
  .thread-status-line {
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    max-inline-size: var(--content-max);
    margin-inline: auto;
    margin-block-end: var(--sp-1h);
    padding: 0.15rem var(--sp-2) 0.15rem var(--sp-2h);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface);
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .status-icon {
    display: inline-grid;
    place-items: center;
    flex-shrink: 0;
    color: var(--icon-muted);
  }

  .thread-status-line[data-kind='woke'] .status-icon {
    color: var(--warn-text);
  }

  .thread-status-line[data-kind='settled'] .status-icon {
    color: var(--status-done);
  }

  .status-text {
    min-inline-size: 0;
  }

  .status-action {
    all: unset;
    margin-inline-start: auto;
    display: inline-flex;
    align-items: center;
    min-block-size: max(1.65rem, var(--target-size));
    padding-inline: var(--sp-2);
    border-radius: var(--r-sm);
    font-weight: 500;
    color: var(--text);
    white-space: nowrap;
    cursor: pointer;
  }

  @media (hover: hover) {
    .status-action:hover {
      background: var(--wash-hover);
    }
  }

  .status-action:active {
    background: var(--wash-press);
  }

  .status-action:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: 1px;
  }
</style>
