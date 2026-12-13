<script lang="ts">
  import { parseSurfaceActionPrompt } from '../lib/stores/reducer';
  import type { QueuedPrompt } from '../lib/types';
  import Icon from './Icon.svelte';

  let { queue, onEditQueueItem, onRemoveQueueItem }: {
    queue: QueuedPrompt[];
    onEditQueueItem?: (entryId: string, text: string, kind?: 'steer' | 'followUp') => void;
    onRemoveQueueItem?: (entryId: string) => void;
  } = $props();
</script>

{#if queue.length > 0}
  <div class="queue-tray" role="region" aria-label="Queued messages">
    <div class="queue-tray-head">
      <span class="queue-tray-title">Queued ({queue.length})</span>
      <span class="queue-tray-hint">Alt+↑ recalls last · click badge to toggle Steer / Next</span>
    </div>
    <ul class="queue-list">
      {#each queue as item (item.id)}
        {@const parsedAction = parseSurfaceActionPrompt(item.text)}
        <li class="queue-row">
          <button
            type="button"
            class="queue-kind-pill"
            data-kind={item.kind}
            title={item.kind === 'steer'
              ? 'Steers mid-run at next step — click to switch to Follow-up'
              : 'Runs after current turn — click to switch to Steer'}
            onclick={() =>
              onEditQueueItem?.(
                item.id,
                item.text,
                item.kind === 'steer' ? 'followUp' : 'steer',
              )}
          >
            {item.kind === 'steer' ? 'Steer' : 'Next'}
          </button>
          <span class="queue-text">
            {parsedAction ? `${parsedAction.title} · ${parsedAction.label}` : item.text}
          </span>
          <button
            type="button"
            class="icon-btn queue-rm"
            aria-label="Remove queued prompt"
            title="Remove"
            onclick={() => onRemoveQueueItem?.(item.id)}
          >
            <Icon name="x" size={12} />
          </button>
        </li>
      {/each}
    </ul>
  </div>
{/if}

<style>

  @media (hover: none) and (pointer: coarse) {
    .queue-tray-hint {
      display: none;
    }
  }

  .queue-tray {
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface);
    padding: var(--sp-1h) var(--sp-2h);
    margin-bottom: var(--sp-1h);
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
  }

  .queue-tray-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .queue-tray-title {
    font-weight: 600;
    color: var(--text);
  }

  .queue-tray-hint {
    color: var(--text-faint);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .queue-list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 3px;
  }

  .queue-row {
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    font-size: var(--text-xs);
  }

  .queue-kind-pill {
    border: 1px solid var(--border-faint);
    border-radius: var(--r-full);
    padding: 0.05rem 0.45rem;
    font-size: 0.65rem;
    font-weight: 600;
    background: var(--wash-hover);
    color: var(--text-muted);
    cursor: pointer;
    flex-shrink: 0;
  }

  .queue-kind-pill:active {
    background: var(--wash-press);
  }

  .queue-kind-pill[data-kind='steer'] {
    background: var(--warning-surface);
    border-color: color-mix(in oklab, var(--warn) 35%, transparent);
    color: var(--warn-text);
  }

  .queue-text {
    flex: 1;
    min-inline-size: 0;
    color: var(--text);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .queue-rm {
    inline-size: 1.35rem;
    block-size: 1.35rem;
    flex-shrink: 0;
  }
  @media (pointer: coarse) {
    .queue-kind-pill { min-block-size: var(--target-size); }
    .queue-rm {
      position: relative;
    }

    .queue-rm::after {
      content: '';
      position: absolute;
      inset: -12px;
    }
  }
</style>
