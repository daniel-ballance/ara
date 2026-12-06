<script lang="ts">
  import type { EditIndexEntry } from '../lib/timelineRows';
  import Icon from './Icon.svelte';

  let { edits, onReveal }: { edits: EditIndexEntry[]; onReveal: (stepId: string) => void } = $props();

  const editMenuRows = $derived.by(() => {
    const totals = new Map<string, number>();
    for (const ed of edits) {
      totals.set(ed.path, (totals.get(ed.path) ?? 0) + 1);
    }
    const seen = new Map<string, number>();
    return edits.map((ed) => {
      const n = (seen.get(ed.path) ?? 0) + 1;
      seen.set(ed.path, n);
      const repeated = (totals.get(ed.path) ?? 0) > 1;
      return {
        ...ed,
        ordinal: repeated ? n : null,
      };
    });
  });
</script>

<div class="edit-index" role="region" aria-label="Edits in this turn">
  {#each editMenuRows as ed, idx (`${ed.stepId}:${idx}`)}
    <button
      type="button"
      class="edit-index-row"
      onclick={() => onReveal(ed.stepId)}
    >
      <Icon name="file-pen-line" size={13} />
      <span class="edit-index-main">
        <span class="edit-index-path">{ed.path}</span>
        {#if ed.ordinal !== null}
          <span class="edit-index-ordinal">#{ed.ordinal}</span>
        {/if}
        {#if ed.detail}
          <span class="edit-index-detail">{ed.detail}</span>
        {/if}
      </span>
      <span class="diff-mini">
        {#if ed.added > 0}<span class="diff-stat-add">+{ed.added}</span>{/if}
        {#if ed.removed > 0}<span class="diff-stat-del">−{ed.removed}</span>{/if}
      </span>
    </button>
  {/each}
</div>

<style>

  .diff-mini {
    display: inline-flex;
    gap: 4px;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    font-weight: 500;
    white-space: nowrap;
  }

  .edit-index {
    display: flex;
    flex-direction: column;
    gap: 2px;
    padding: var(--sp-1);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--surface);
    min-inline-size: 0;
  }

  .edit-index-row {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    inline-size: 100%;
    min-inline-size: 0;
    min-block-size: max(var(--h-control-sm), var(--target-size));
    padding-inline: var(--sp-2);
    border: 0;
    border-radius: var(--r-sm);
    background: transparent;
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    color: var(--text);
    text-align: start;
    cursor: pointer;
  }

  @media (hover: hover) {
    .edit-index-row:hover {
      background: var(--wash-hover);
    }
  }

  .edit-index-row:active {
    background: var(--wash-press);
  }

  .edit-index-main {
    flex: 1;
    min-inline-size: 0;
    display: inline-flex;
    align-items: baseline;
    gap: var(--sp-1h);
    overflow: hidden;
  }

  .edit-index-path {
    flex-shrink: 0;
    max-inline-size: 55%;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .edit-index-ordinal {
    flex-shrink: 0;
    font-size: var(--text-2xs);
    color: var(--text-muted);
    padding: 0 0.3rem;
    border-radius: var(--r-xs);
    background: var(--wash-hover);
  }

  .edit-index-detail {
    flex: 1;
    min-inline-size: 0;
    color: var(--text-muted);
    font-size: var(--text-2xs);
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }
</style>
