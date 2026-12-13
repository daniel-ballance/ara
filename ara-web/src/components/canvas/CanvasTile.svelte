<script lang="ts">
  import CanvasToolsToggle from './CanvasToolsToggle.svelte';
  import Icon from '../Icon.svelte';
  import A2UISurface from '../A2UISurface.svelte';
  import { surfaceRecordToA2UIState, type A2UIActionMessage } from '../../lib/a2ui';
  import type { CustomA2UIRenderer } from '../../lib/customizations.svelte';
  import type { CanvasActivityEntry } from '../../lib/stores/canvasCoDrive';
  import type { CanvasPage, SurfaceRecord, TileSize } from '../../lib/types';

  interface Props {
    tile: SurfaceRecord;
    focused?: boolean;
    highlightedId: string | null;
    tileAct?: CanvasActivityEntry;
    draggingId?: string | null;
    dragOverId?: string | null;
    effectivePages?: CanvasPage[];
    activePage?: CanvasPage;
    idx?: number;
    tileCount?: number;
    /** Roving tabindex for the title button: only the current tile header is in the Tab order. */
    headerTabIndex?: number;
    getCustomRenderer?: (kind: string) => CustomA2UIRenderer | undefined;
    customVersion: number;
    onFocusTile: (instanceId: string | null) => void;
    onDismissTile: (instanceId: string) => void;
    onAction: (instanceId: string, msg: A2UIActionMessage) => void;
    onDataChange: (instanceId: string, nextDataModel: Record<string, unknown>) => void;
    onCopied?: (msg: string) => void;
    onMoveTileToPage?: (instanceId: string, targetPageId: string) => void;
    onResizeTile?: (instanceId: string, size: TileSize) => void;
    moveBy?: (instanceId: string, delta: -1 | 1) => void;
    handleDragOver?: (instanceId: string, event: DragEvent) => void;
    handleDragStart?: (instanceId: string, event: DragEvent) => void;
    handleDrop?: (instanceId: string, event: DragEvent) => void;
    handleDragEnd?: () => void;
  }

  let {
    tile, focused = false, highlightedId, tileAct, draggingId, dragOverId,
    effectivePages = [], activePage, idx = 0, tileCount = 1, headerTabIndex = 0,
    getCustomRenderer, customVersion, onFocusTile, onDismissTile, onAction, onDataChange, onCopied,
    onMoveTileToPage, onResizeTile, moveBy, handleDragOver, handleDragStart, handleDrop, handleDragEnd,
  }: Props = $props();

  const SIZE_CYCLE: TileSize[] = ['compact', 'normal', 'wide'];

  function activityLabel(act: CanvasActivityEntry): string {
    const who = act.actor === 'model' ? 'Agent' : 'You';
    if (act.phase === 'running') return `${who} running ${act.tool}…`;
    if (act.phase === 'failed') return `${act.tool} failed`;
    if (act.phase === 'cancelled') return `${act.tool} cancelled`;
    return act.durationMs != null ? `${who} ran ${act.tool} (${act.durationMs}ms)` : `${who} ran ${act.tool}`;
  }


  function nextSize(cur: TileSize): TileSize {
    const idx = SIZE_CYCLE.indexOf(cur);
    return SIZE_CYCLE[(idx + 1) % SIZE_CYCLE.length];
  }

  function sizeLabel(cur: TileSize): string {
    if (cur === 'compact') return 'S';
    if (cur === 'wide') return 'W';
    return 'M';
  }
</script>

<!-- Keyboard entry point for the tile (see `canvasKeyboard.ts`): Enter/Space toggles maximize. -->
{#snippet titleButton()}
  <button
    type="button"
    class="stage-tile-focus"
    data-tile-focus={tile.instanceId}
    data-tile-index={focused ? undefined : idx}
    tabindex={headerTabIndex}
    aria-pressed={focused}
    title={focused
      ? 'Enter or Esc: back to all tiles · [ ]: switch page'
      : 'Enter: maximize · ←/→ or j/k: next tile · [ ]: switch page'}
    onclick={() => onFocusTile(focused ? null : tile.instanceId)}
  >
    {tile.payload.title || tile.surfaceId}
  </button>
{/snippet}

{#if focused}
  <article
    class="stage-tile stage-tile-focused"
    data-tile-id={tile.instanceId}
    data-size="wide"
    data-highlighted={highlightedId === tile.instanceId || undefined}
    data-stale={tile.stale || undefined}
    data-activity-phase={tileAct?.phase}
    data-activity-actor={tileAct?.actor}
  >
    <div class="stage-tile-header">
      <h3 class="stage-tile-title">{@render titleButton()}</h3>
      {#if tileAct}
        <span
          class="stage-activity-pill"
          data-phase={tileAct.phase}
          data-actor={tileAct.actor}
          role="status"
          aria-live="polite"
        >
          {activityLabel(tileAct)}
        </span>
      {/if}
      {#if tile.ownerKind === 'extension'}
        <span class="stage-badge ext">Ext</span>
      {/if}
      {#if tile.stale}
        <span class="stage-badge stale">Expired</span>
      {/if}
      <div class="stage-tile-controls">
        <button
          type="button"
          class="tile-icon-btn"
          onclick={() => onFocusTile(null)}
          title="Exit focus"
          aria-label="Exit focus"
        >
          <Icon name="minimize-2" size={13} />
        </button>
        <button
          type="button"
          class="tile-icon-btn"
          onclick={() => onDismissTile(tile.instanceId)}
          title="Dismiss tile"
          aria-label="Dismiss {tile.payload.title || tile.surfaceId}"
        >
          <Icon name="x" size={13} />
        </button>
      </div>
    </div>

    <div class="stage-tile-body">
      {#if tile.payload.kind === 'a2ui'}
        <A2UISurface
          surface={surfaceRecordToA2UIState(tile)}
          instanceId={tile.instanceId}
          title={tile.payload.title ?? null}
          stale={tile.stale}
          embedded={true}
          lastInteraction={tile.lastInteraction ?? null}
          {getCustomRenderer}
          {customVersion}
          onAction={(msg) => onAction(tile.instanceId, msg)}
          onDataChange={(_sid, nextModel) => onDataChange(tile.instanceId, nextModel)}
          {onCopied}
        />
      {:else}
        <div class="stage-mcp-placeholder">
          <p class="stage-mcp-uri">{tile.payload.resource_uri}</p>
          <pre class="code-scroll"><code>{JSON.stringify(tile.payload.descriptor ?? {}, null, 2)}</code></pre>
        </div>
      {/if}
    </div>
  </article>
{:else}
  <article
    class="stage-tile"
    data-tile-id={tile.instanceId}
    data-tile-index={idx}
    data-size={tile.size}
    data-highlighted={highlightedId === tile.instanceId || undefined}
    data-stale={tile.stale || undefined}
    data-activity-phase={tileAct?.phase}
    data-activity-actor={tileAct?.actor}
    data-dragging={draggingId === tile.instanceId || undefined}
    data-drag-over={dragOverId === tile.instanceId || undefined}
    ondragover={(e) => handleDragOver?.(tile.instanceId, e)}
    ondrop={(e) => handleDrop?.(tile.instanceId, e)}
    ondragend={handleDragEnd}
  >
    <!-- svelte-ignore a11y_no_static_element_interactions -->
    <div
      class="stage-tile-header"
      draggable={tileCount > 1}
      ondragstart={(e) => handleDragStart?.(tile.instanceId, e)}
    >
      {#if tileCount > 1}
        <span class="stage-drag-handle" aria-hidden="true" title="Drag to reorder">
          <Icon name="grip-vertical" size={12} />
        </span>
      {/if}
      <h3 class="stage-tile-title">{@render titleButton()}</h3>
      {#if tileAct}
        <span
          class="stage-activity-pill"
          data-phase={tileAct.phase}
          data-actor={tileAct.actor}
          role="status"
          aria-live="polite"
        >
          {activityLabel(tileAct)}
        </span>
      {/if}
      {#if tile.ownerKind === 'extension'}
        <span class="stage-badge ext">Ext</span>
      {/if}
      {#if tile.stale}
        <span class="stage-badge stale">Expired</span>
      {/if}

      <CanvasToolsToggle label="Actions for {tile.payload.title || tile.surfaceId}" />
      <div class="stage-tile-controls">
        {#if effectivePages.length > 1 && onMoveTileToPage}
          <select
            class="tile-page-select"
            value={tile.pageId || activePage?.id || 'main'}
            aria-label="Move {tile.payload.title || tile.surfaceId} to page"
            title="Move tile to another page"
            onchange={(e) => {
              const targetId = e.currentTarget.value;
              if (targetId && targetId !== (tile.pageId || activePage?.id)) {
                onMoveTileToPage?.(tile.instanceId, targetId);
              }
            }}
          >
            {#each effectivePages as p (p.id)}
              <option value={p.id}>{p.title}</option>
            {/each}
          </select>
        {/if}
        {#if tileCount > 1}
          <button
            type="button"
            class="tile-icon-btn"
            disabled={idx === 0}
            onclick={() => moveBy?.(tile.instanceId, -1)}
            title="Move earlier"
            aria-label="Move {tile.payload.title || tile.surfaceId} earlier"
          >
            <Icon name="arrow-up" size={12} />
          </button>
          <button
            type="button"
            class="tile-icon-btn"
            disabled={idx === tileCount - 1}
            onclick={() => moveBy?.(tile.instanceId, 1)}
            title="Move later"
            aria-label="Move {tile.payload.title || tile.surfaceId} later"
          >
            <Icon name="arrow-down" size={12} />
          </button>
        {/if}
        <button
          type="button"
          class="tile-size-btn"
          onclick={() => onResizeTile?.(tile.instanceId, nextSize(tile.size))}
          title="Cycle tile size (currently {tile.size})"
          aria-label="Resize {tile.payload.title || tile.surfaceId} ({tile.size})"
        >
          {sizeLabel(tile.size)}
        </button>
        <button
          type="button"
          class="tile-icon-btn"
          onclick={() => onFocusTile(tile.instanceId)}
          title="Focus tile"
          aria-label="Focus {tile.payload.title || tile.surfaceId}"
        >
          <Icon name="maximize-2" size={12} />
        </button>
        <button
          type="button"
          class="tile-icon-btn"
          onclick={() => onDismissTile(tile.instanceId)}
          title="Dismiss tile"
          aria-label="Dismiss {tile.payload.title || tile.surfaceId}"
        >
          <Icon name="x" size={12} />
        </button>
      </div>
    </div>

    <div class="stage-tile-body">
      {#if tile.payload.kind === 'a2ui'}
        <A2UISurface
          surface={surfaceRecordToA2UIState(tile)}
          instanceId={tile.instanceId}
          title={tile.payload.title ?? null}
          stale={tile.stale}
          embedded={true}
          compact={tile.size === 'compact'}
          lastInteraction={tile.lastInteraction ?? null}
          {getCustomRenderer}
          {customVersion}
          onAction={(msg) => onAction(tile.instanceId, msg)}
          onDataChange={(_sid, nextModel) => onDataChange(tile.instanceId, nextModel)}
          {onCopied}
        />
      {:else}
        <div class="stage-mcp-placeholder">
          <p class="stage-mcp-uri">{tile.payload.resource_uri}</p>
          <pre class="code-scroll"><code>{JSON.stringify(tile.payload.descriptor ?? {}, null, 2)}</code></pre>
        </div>
      {/if}
    </div>
  </article>
{/if}

<style>

  .tile-page-select {
    flex: 0 1 auto;
    min-inline-size: 0;
    max-inline-size: 6.5rem;
    block-size: 1.5rem;
    padding: 0 0.35rem;
    border: 1px solid var(--border-faint);
    border-radius: var(--r-sm);
    text-overflow: ellipsis;
    background: var(--surface);
    color: var(--text-muted);
    font: inherit;
    font-size: var(--text-2xs);
    cursor: pointer;
  }
  @container stage (inline-size >= 36rem) {

    .stage-tile:only-child,
    .stage-tile[data-size='wide'] {
      grid-column: 1 / -1;
    }
  }

  .stage-tile {
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface);
    overflow: clip;
    min-inline-size: 0;
    contain: layout style;
    transition: border-color var(--dur-1), box-shadow var(--dur-1), opacity var(--dur-1);
  }

  .stage-tile[data-highlighted='true'] {
    border-color: var(--accent);
    box-shadow: 0 0 0 2px color-mix(in srgb, var(--accent) 28%, transparent);
  }

  .stage-tile[data-drag-over='true'] {
    border-color: var(--accent);
    border-style: dashed;
  }

  .stage-tile[data-dragging='true'] {
    opacity: 0.55;
  }

  .stage-tile[data-stale='true'] {
    border-color: color-mix(in srgb, var(--warning) 45%, var(--border));
  }

  .stage-tile-header {
    display: flex;
    align-items: center;
    gap: 0.4rem;
    min-block-size: 2.2rem;
    padding-inline: var(--sp-2) var(--sp-2);
    border-block-end: 1px solid var(--border-faint);
    background: color-mix(in srgb, var(--surface-raised) 55%, transparent);
  }

  .stage-drag-handle {
    display: grid;
    place-items: center;
    color: var(--icon-muted);
    cursor: grab;
    flex-shrink: 0;
  }

  .stage-tile-title {
    margin: 0;
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--text);
    min-inline-size: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .stage-tile-focus {
    display: block;
    max-inline-size: 100%;
    padding: 0.1rem 0.2rem;
    border: 0;
    border-radius: var(--r-sm);
    background: none;
    color: inherit;
    font: inherit;
    text-align: start;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    cursor: pointer;
  }

  /* Inset ring: the title and tile clip overflow, so an outset outline would be cut off. */
  .stage-tile-focus:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
  }

  .stage-badge {
    font-size: var(--text-2xs);
    font-weight: 600;
    padding: 0.05rem 0.35rem;
    border-radius: var(--r-full);
    flex-shrink: 0;
  }

  .stage-badge.ext {
    background: color-mix(in srgb, var(--accent) 14%, transparent);
    color: var(--accent);
  }

  .stage-badge.stale {
    background: color-mix(in srgb, var(--warning) 16%, transparent);
    color: var(--warning);
  }

  .stage-tile-controls {
    margin-inline-start: auto;
    display: inline-flex;
    align-items: center;
    gap: 0.15rem;
    flex-shrink: 0;
    max-inline-size: 100%;
  }

  .tile-icon-btn,
  .tile-size-btn {
    display: inline-grid;
    place-items: center;
    min-inline-size: max(1.5rem, var(--target-size));
    min-block-size: max(1.5rem, var(--target-size));
    padding-inline: 0.25rem;
    border: none;
    border-radius: var(--r-sm);
    background: transparent;
    color: var(--text-muted);
    font-size: var(--text-2xs);
    font-weight: 600;
    cursor: pointer;
  }

  @media (hover: hover) {
    .tile-icon-btn:hover:not(:disabled),
    .tile-size-btn:hover:not(:disabled) {
      background: var(--surface-raised);
      color: var(--text);
    }
  }

  .tile-icon-btn:active:not(:disabled),
  .tile-size-btn:active:not(:disabled) {
    background: var(--wash-press);
    color: var(--text);
  }

  .tile-icon-btn:disabled {
    opacity: 0.32;
    cursor: default;
  }

  .stage-tile-body {
    min-inline-size: 0;
  }

  .stage-mcp-placeholder {
    padding: var(--sp-3);
  }

  .stage-mcp-uri {
    margin: 0 0 var(--sp-2);
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  @container stage (inline-size < 40rem) {
    .stage-tile:not(.stage-tile-focused) .stage-tile-controls { flex-basis: 100%; justify-content: flex-end; flex-wrap: wrap; }
    .stage-tile-focus { min-block-size: 2.75rem; }

    .stage-tile-header {
      min-block-size: 2rem;
      flex-wrap: wrap;
    }
  }

  @media (pointer: coarse) {
    .stage-drag-handle {
      display: none;
    }

    /* 44px targets + 16px (no-zoom) select text can't fit beside the title on narrow tiles:
     * wrap the controls onto their own row and let the page select shrink/ellipsize. */
    .stage-tile-header {
      flex-wrap: wrap;
      row-gap: 0.15rem;
      padding-block: 0.15rem;
    }

    .stage-tile-controls {
      gap: 0.25rem;
      flex-shrink: 1;
      min-inline-size: 0;
    }

    .tile-page-select {
      block-size: auto;
      min-block-size: var(--target-size);
      max-inline-size: min(9rem, 40cqi);
    }
  }

  .stage-tile[data-activity-phase='running'] {
    border-color: var(--accent);
    box-shadow: 0 0 0 1px color-mix(in srgb, var(--accent) 45%, transparent);
  }

  .stage-tile[data-activity-phase='completed'][data-activity-actor='model'] {
    border-color: color-mix(in srgb, var(--ok) 55%, var(--border));
  }

  .stage-tile[data-activity-phase='failed'] {
    border-color: color-mix(in srgb, var(--err) 60%, var(--border));
  }

  .stage-activity-pill {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 1px 7px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 500;
    white-space: nowrap;
    max-width: 240px;
    overflow: hidden;
    text-overflow: ellipsis;
    background: color-mix(in srgb, var(--accent) 14%, transparent);
    color: var(--accent);
  }

  .stage-activity-pill[data-phase='completed'] {
    background: var(--ok-surface);
    color: var(--ok-text);
  }

  .stage-activity-pill[data-phase='failed'] {
    background: var(--error-surface);
    color: var(--err-text);
  }

  .stage-activity-pill[data-phase='cancelled'] {
    background: color-mix(in srgb, var(--text-muted) 14%, transparent);
    color: var(--text-muted);
  }

  @media (prefers-reduced-motion: no-preference) {
    .stage-activity-pill[data-phase='running'] {
      animation: stage-activity-pulse 1.6s ease-in-out infinite;
    }
  }

  /* Scoped with the pill that uses it (Svelte scopes keyframe names per component). */
  @keyframes stage-activity-pulse {
    0%, 100% {
      opacity: 1;
    }
    50% {
      opacity: 0.62;
    }
  }
</style>
