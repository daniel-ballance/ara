<script lang="ts">
  import Icon from '../Icon.svelte';
  import type { CanvasTemplateSummary } from '../../lib/types';

  interface Props {
    mode: 'split' | 'tabs' | 'app';
    templates: CanvasTemplateSummary[];
    totalTileCount: number;
    onApplyTemplate?: (name: string, mode?: 'replace' | 'append' | 'new_page') => void;
    onRefreshTemplates?: () => void;
  }

  let { mode, templates, totalTileCount, onApplyTemplate, onRefreshTemplates }: Props = $props();
  let templatePopoverEl: HTMLDivElement | undefined = $state();
  const templatePopoverId = $derived('canvas-templates-popover-' + mode);

  function pickTemplate(name: string, applyMode?: 'replace' | 'append' | 'new_page') {
    templatePopoverEl?.hidePopover?.();
    onApplyTemplate?.(name, applyMode);
  }
</script>

{#if templates.length > 0 && onApplyTemplate}
  <button
    type="button"
    class="stage-chip-btn"
    popovertarget={templatePopoverId}
    onclick={() => onRefreshTemplates?.()}
    title="Open a saved Canvas template"
  >
    <Icon name="app-window" size={12} />
    <span>Templates</span>
  </button>
  <div
    bind:this={templatePopoverEl}
    id={templatePopoverId}
    popover="auto"
    class="template-popover"
  >
    <div class="template-popover-head">
      <span>Canvas Templates</span>
      <span class="template-popover-count">{templates.length}</span>
    </div>
    <div class="template-popover-list">
      {#each templates as tpl (tpl.name)}
        <div class="template-popover-entry">
          <button
            type="button"
            class="template-popover-item"
            disabled={!tpl.readyOutOfBox}
            onclick={() => pickTemplate(tpl.name)}
            title={tpl.readyOutOfBox
              ? `Open ${tpl.title}`
              : `Requires dynamic inputs — ask Ara to apply template "${tpl.name}"`}
          >
            <span class="template-item-row">
              <span class="template-item-title-wrap">
                <span class="template-item-title">{tpl.title}</span>
                {#if tpl.kind === 'live_module'}
                  <span class="template-live-badge">Live</span>
                {/if}
              </span>
              <span class="template-item-meta">
                {#if (tpl.pageCount ?? 1) > 1}{tpl.pageCount}p · {/if}{tpl.tileCount} {tpl.tileCount === 1 ? 'tile' : 'tiles'} · {tpl.source}
              </span>
            </span>
            {#if tpl.description}
              <span class="template-item-desc">{tpl.description}</span>
            {/if}
            {#if !tpl.readyOutOfBox}
              <span class="template-item-hint">Ask Ara to populate inputs</span>
            {/if}
          </button>
          {#if tpl.readyOutOfBox && totalTileCount > 0}
            <button
              type="button"
              class="template-new-page-btn"
              onclick={() => pickTemplate(tpl.name, 'new_page')}
              title="Open {tpl.title} on a new Canvas page"
              aria-label="Open {tpl.title} on a new page"
            >
              <Icon name="plus" size={11} />
            </button>
          {/if}
        </div>
      {/each}
    </div>
  </div>
{/if}

<style>

  .template-popover-entry {
    display: flex;
    align-items: stretch;
    gap: 2px;
  }

  .template-popover-entry .template-popover-item {
    flex: 1 1 auto;
    min-inline-size: 0;
  }

  .template-new-page-btn {
    flex: none;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    inline-size: 1.75rem;
    border: 0;
    border-radius: var(--r-md);
    background: transparent;
    color: var(--text-muted);
    cursor: pointer;
  }

  .template-new-page-btn:hover {
    background: var(--surface-raised);
    color: var(--text);
  }

  .stage-chip-btn {
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    padding: 0.2rem 0.5rem;
    border-radius: var(--r-md);
    border: 1px solid var(--border-faint);
    background: var(--surface);
    color: var(--text-muted);
    font-size: var(--text-xs);
    font-weight: 500;
    cursor: pointer;
  }

  @media (hover: hover) {
    .stage-chip-btn:hover {
      color: var(--text);
      border-color: var(--border);
    }
  }

  .stage-chip-btn:active {
    background: var(--wash-press);
    color: var(--text);
    border-color: var(--border);
  }

  .template-popover {
    padding: 0;
    inline-size: min(20rem, calc(100vw - 1.5rem));
    max-block-size: min(24rem, 70dvh);
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface-overlay);
    color: var(--text);
    box-shadow: var(--shadow-modal);
    overflow: hidden;
  }

  .template-popover:popover-open {
    display: flex;
    flex-direction: column;
  }

  @supports (position-area: block-end) {
    .template-popover {
      inset: auto;
      margin: 4px 0 0 0;
      position-area: block-end span-inline-start;
      position-try-fallbacks: flip-block, flip-inline, flip-block flip-inline;
    }
  }

  .template-popover-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: var(--sp-2) var(--sp-3);
    border-bottom: 1px solid var(--border-faint);
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--text-muted);
  }

  .template-popover-count {
    font-family: var(--font-mono);
  }

  .template-popover-list {
    display: flex;
    flex-direction: column;
    overflow-y: auto;
    padding: var(--sp-1);
    gap: 2px;
  }

  .template-popover-item {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 2px;
    padding: var(--sp-2) var(--sp-2h);
    border: 0;
    border-radius: var(--r-md);
    background: transparent;
    color: var(--text);
    font: inherit;
    text-align: left;
    cursor: pointer;
  }

  .template-popover-item:hover:not(:disabled),
  .template-popover-item:focus-visible:not(:disabled) {
    background: var(--surface-raised);
  }

  .template-popover-item:disabled {
    opacity: 0.55;
    cursor: default;
  }

  .template-item-row {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: var(--sp-2);
    inline-size: 100%;
  }

  .template-item-title-wrap {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1h);
    min-inline-size: 0;
  }

  .template-item-title {
    font-size: var(--text-sm);
    font-weight: 500;
  }

  .template-live-badge {
    display: inline-flex;
    align-items: center;
    padding: 0 0.35rem;
    border-radius: var(--r-sm);
    background: color-mix(in srgb, var(--accent) 16%, transparent);
    color: var(--accent);
    font-size: 0.65rem;
    font-weight: 600;
    letter-spacing: 0.02em;
    text-transform: uppercase;
  }

  .template-item-meta {
    font-size: var(--text-xs);
    color: var(--text-muted);
    white-space: nowrap;
  }

  .template-item-desc {
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .template-item-hint {
    font-size: var(--text-xs);
    color: var(--accent);
  }

  @media (pointer: coarse) {

    .stage-chip-btn {
      min-block-size: var(--target-size);
    }
  }
</style>
