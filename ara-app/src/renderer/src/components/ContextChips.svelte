<script lang="ts">
  import type { ContextChip } from '../lib/codriverContext';

  let { chips }: { chips: ContextChip[] } = $props();
</script>

{#if chips.length}
  <ul aria-label="CoDriver context">
    {#each chips as chip (chip.kind)}
      <li>
        {#if chip.details?.length}
          <details>
            <summary class="chip">{chip.label}</summary>
            <ul class="details">
              {#each chip.details as detail, i (i)}<li>{detail}</li>{/each}
            </ul>
          </details>
        {:else}
          <span class="chip" data-kind={chip.kind}>{chip.label}</span>
        {/if}
      </li>
    {/each}
  </ul>
{/if}

<style>
  ul { display: flex; flex-wrap: wrap; gap: var(--sp-1); list-style: none; padding: 0; margin: 0; }
  .chip { display: inline-block; border: 1px solid var(--border); border-radius: var(--r-sm); padding: var(--sp-1) var(--sp-2); font-size: var(--text-xs); overflow-wrap: anywhere; }
  summary.chip { display: list-item; cursor: pointer; }
  .chip[data-kind='observe'] { background: var(--warning-surface); color: var(--warn); }
  .details { display: grid; padding: var(--sp-1) var(--sp-2); font-size: var(--text-xs); color: var(--text-muted); overflow-wrap: anywhere; }
</style>
