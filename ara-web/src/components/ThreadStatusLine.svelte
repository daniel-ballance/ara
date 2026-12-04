<script lang="ts">
  import { canTriage, compactAge, isSnoozed, snoozeRemaining, wokeAt } from '../lib/threadLifecycle';
  import type { SessionSummary, ThreadStatus } from '../lib/types';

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

  const line = $derived.by(() => {
    if (!summary) return null;
    if (isSnoozed(summary, live, now)) {
      return {
        text: `Snoozed, ${snoozeRemaining(summary.snoozed_until, now)} left`,
        action: 'Wake now',
        run: onWake,
      };
    }
    if (settled) {
      const age = summary.settled_at ? compactAge(summary.settled_at, now) : '';
      const when = age === 'now' ? ' just now' : age ? ` ${age} ago` : '';
      return { text: `Settled${when}`, action: 'Un-settle', run: onUnsettle };
    }
    if (canTriage(live) && wokeAt(summary, now) !== null) {
      return { text: 'Woke from snooze', action: 'Dismiss', run: onDismissWoke };
    }
    return null;
  });
</script>

{#if line}
  <div class="thread-status-line" role="status">
    <span>{line.text}</span>
    <span aria-hidden="true">·</span>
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
    padding: 0 var(--sp-1) var(--sp-1h);
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .status-action {
    all: unset;
    display: inline-flex;
    align-items: center;
    min-block-size: var(--target-size);
    padding-inline: var(--sp-1);
    border-radius: var(--r-sm);
    font-weight: 500;
    color: var(--text);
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
