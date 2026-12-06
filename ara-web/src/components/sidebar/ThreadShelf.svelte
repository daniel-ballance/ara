<script lang="ts">
  import Icon from '../Icon.svelte';
  import type { Snippet } from 'svelte';
  import { SETTLED_PAGE_STEP, type Shelf } from '../../lib/sidebarRail.svelte';
  import type { SidebarRow } from '../../lib/threadLifecycle';

  interface Props {
    kind: Shelf;
    label: string;
    rows: SidebarRow[];
    shown: SidebarRow[];
    expanded: boolean;
    searching: boolean;
    multiProject: boolean;
    onToggle: () => void;
    onShowMore: () => void;
    renderRow: Snippet<[SidebarRow, 'folder' | 'card' | 'slim']>;
  }

  let { kind, label, rows, shown, expanded, searching, multiProject, onToggle, onShowMore, renderRow }: Props = $props();
</script>

<section class="shelf" data-shelf={kind}>
  <button
    type="button"
    class="shelf-header"
    aria-expanded={expanded}
    disabled={searching}
    onclick={onToggle}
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
        {@render renderRow(row, kind === 'working' ? (multiProject ? 'card' : 'folder') : 'slim')}
      {/each}
    </ul>
  {/if}
  {#if kind === 'settled' && expanded && !searching && rows.length > shown.length}
    <button
      type="button"
      class="shelf-more"
      onclick={onShowMore}
    >
      Show {Math.min(SETTLED_PAGE_STEP, rows.length - shown.length)} more
    </button>
  {/if}
</section>

<style>

  .shelf-ul {
    padding-inline-start: 0;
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
</style>
