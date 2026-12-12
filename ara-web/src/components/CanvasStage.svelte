<script lang="ts">
  import { tick } from 'svelte';
  import { type A2UIActionMessage } from '../lib/a2ui';
  import { neighbourTileIndex, stageFocusTarget, tileIdFromTarget, tileIndexFromTarget } from '../lib/canvasFocus';
  import { canvasKeyAction } from '../lib/canvasKeyboard';
  import type { CustomA2UIRenderer } from '../lib/customizations.svelte';
  import type { CanvasActivityEntry } from '../lib/stores/canvasCoDrive';
  import type {
    CanvasLayout,
    CanvasPage,
    CanvasTemplateSummary,
    SurfaceRecord,
    TileSize,
  } from '../lib/types';
  import CanvasPageTabs from './canvas/CanvasPageTabs.svelte';
  import CanvasTile from './canvas/CanvasTile.svelte';
  import CanvasTemplatePicker from './canvas/CanvasTemplatePicker.svelte';
  import CanvasToolsToggle from './canvas/CanvasToolsToggle.svelte';
  import Icon from './Icon.svelte';

  interface Props {
    tiles: SurfaceRecord[];
    layout: CanvasLayout;
    pages?: CanvasPage[];
    activePageId?: string;
    unreadByPage?: Record<string, number>;
    activityByInstance?: Record<string, CanvasActivityEntry>;
    followAgent?: boolean;
    isAppLayout?: boolean;
    copilotOpen?: boolean;
    focusedId: string | null;
    highlightedId: string | null;
    mode: 'split' | 'tabs' | 'app';
    templates?: CanvasTemplateSummary[];
    hasSaveableTiles?: boolean;
    getCustomRenderer?: (kind: string) => CustomA2UIRenderer | undefined;
    customVersion?: number;
    onClose: () => void;
    onFocusTile: (instanceId: string | null) => void;
    onReorder: (order: string[]) => void;
    onResizeTile: (instanceId: string, size: TileSize) => void;
    onResetLayout: () => void;
    onDismissTile: (instanceId: string) => void;
    onAction: (instanceId: string, msg: A2UIActionMessage) => void;
    onDataChange: (instanceId: string, nextDataModel: Record<string, unknown>) => void;
    onSelectPage?: (pageId: string) => void;
    onCreatePage?: (title: string, afterPageId?: string) => void;
    onRenamePage?: (pageId: string, title: string) => void;
    onReorderPages?: (pageOrder: string[]) => void;
    onRemovePage?: (pageId: string) => void;
    onMoveTileToPage?: (instanceId: string, targetPageId: string) => void;
    onApplyTemplate?: (name: string, mode?: 'replace' | 'append' | 'new_page') => void;
    onOpenSaveTemplate?: () => void;
    onRefreshTemplates?: () => void;
    onToggleFollowAgent?: () => void;
    onToggleAppLayout?: () => void;
    onToggleCopilot?: () => void;
    onCopied?: (msg: string) => void;
  }

  let {
    tiles,
    layout,
    pages = [],
    activePageId = 'main',
    unreadByPage = {},
    activityByInstance = {},
    followAgent = true,
    isAppLayout = false,
    copilotOpen = true,
    focusedId,
    highlightedId,
    mode,
    templates = [],
    hasSaveableTiles = false,
    getCustomRenderer,
    customVersion = 0,
    onClose,
    onFocusTile,
    onReorder,
    onResizeTile,
    onResetLayout,
    onDismissTile,
    onAction,
    onDataChange,
    onSelectPage,
    onCreatePage,
    onRenamePage,
    onReorderPages,
    onRemovePage,
    onMoveTileToPage,
    onApplyTemplate,
    onOpenSaveTemplate,
    onRefreshTemplates,
    onToggleFollowAgent,
    onToggleAppLayout,
    onToggleCopilot,
    onCopied,
  }: Props = $props();

  let draggingId = $state<string | null>(null);
  let dragOverId = $state<string | null>(null);
  let pageTabs: CanvasPageTabs | undefined = $state();
  let creatingPage = $state(false);
  let renamingPageId = $state<string | null>(null);
  let sectionEl: HTMLElement | undefined = $state();
  /** Roving tabindex: index of the grid tile whose header is in the Tab order. */
  let currentTileIdx = $state(0);

  const effectivePages = $derived<CanvasPage[]>(
    pages.length > 0 ? pages : [{ id: 'main', title: 'Main', order: tiles.map((t) => t.instanceId) }],
  );
  const activePage = $derived(
    effectivePages.find((p) => p.id === activePageId) ?? effectivePages[0],
  );
  const showPageBar = $derived(
    creatingPage ||
      renamingPageId !== null ||
      effectivePages.length > 1 ||
      (effectivePages.length === 1 &&
        (effectivePages[0].id !== 'main' || effectivePages[0].title !== 'Main')),
  );
  const totalTileCount = $derived(
    effectivePages.reduce((sum, p) => sum + p.order.length, 0) || tiles.length,
  );
  const focusedTile = $derived(
    focusedId ? (tiles.find((t) => t.instanceId === focusedId) ?? null) : null,
  );
  const readyTemplates = $derived(templates.filter((t) => t.readyOutOfBox));
  const showStageHeader = $derived(
    mode === 'split' ||
      mode === 'app' ||
      focusedTile !== null ||
      layout.userArranged ||
      hasSaveableTiles ||
      templates.length > 0 ||
      Boolean(onCreatePage) ||
      showPageBar,
  );

  const rovingTileIdx = $derived(Math.min(currentTileIdx, Math.max(0, tiles.length - 1)));

  $effect(() => {
    void activePage?.id;
    currentTileIdx = 0;
  });

  function tileHeaderButton(selector: string): HTMLButtonElement | null {
    return sectionEl?.querySelector<HTMLButtonElement>(`[data-tile-focus]${selector}`) ?? null;
  }

  /** Focus the tile header at `index`, else the selected page tab, else the stage (never `<body>`). */
  function focusStage(index: number | null) {
    if (!sectionEl) return;
    const target = stageFocusTarget(sectionEl, index);
    if (target.dataset?.tileIndex !== undefined) currentTileIdx = Number(target.dataset.tileIndex);
    target.focus?.();
  }

  /** A keyboard-focused tile that is being dismissed / moved away, to refocus its neighbour. */
  let pendingRefocus: { instanceId: string; index: number } | null = null;

  function trackFocusedRemoval(instanceId: string) {
    if (tileIdFromTarget(document.activeElement) !== instanceId) return;
    pendingRefocus = { instanceId, index: Math.max(0, tiles.findIndex((t) => t.instanceId === instanceId)) };
  }

  function dismissTile(instanceId: string) {
    trackFocusedRemoval(instanceId);
    onDismissTile(instanceId);
  }

  function moveTileToPage(instanceId: string, targetPageId: string) {
    trackFocusedRemoval(instanceId);
    onMoveTileToPage?.(instanceId, targetPageId);
  }

  // The removal lands with the server commit, so restore focus when the tile actually leaves.
  $effect(() => {
    const ids = tiles.map((t) => t.instanceId);
    const pending = pendingRefocus;
    if (!pending || ids.includes(pending.instanceId)) return;
    pendingRefocus = null;
    void tick().then(() => {
      const active = document.activeElement;
      if (active && active !== document.body) return;
      focusStage(neighbourTileIndex(pending.index, ids.length));
    });
  });

  /** Toggle the maximized tile; keeps keyboard focus on that tile's header across the view swap. */
  function setFocusedTile(instanceId: string | null) {
    const target = instanceId ?? focusedId;
    const hadFocus = Boolean(sectionEl?.contains(document.activeElement));
    onFocusTile(instanceId);
    if (!hadFocus || !target) return;
    void tick().then(() => {
      const btn = tileHeaderButton(`[data-tile-focus="${CSS.escape(target)}"]`);
      if (btn?.dataset.tileIndex) currentTileIdx = Number(btn.dataset.tileIndex);
      btn?.focus();
    });
  }

  function handleStageKeydown(event: KeyboardEvent) {
    const header = (event.target as Element | null)?.closest?.('.stage-tile-header');
    const index = header?.querySelector<HTMLElement>('[data-tile-focus]')?.dataset.tileIndex;
    const action = canvasKeyAction(event, {
      tileIndex: index === undefined ? null : Number(index),
      tileCount: tiles.length,
      focusedView: focusedTile !== null,
      // Without a page selector `[`/`]` map to nothing, so they are not swallowed (no preventDefault).
      pageIds: onSelectPage ? effectivePages.map((p) => p.id) : [],
      activePageId: activePage?.id ?? 'main',
    });
    if (!action) return;
    event.preventDefault();
    event.stopPropagation();
    if (action.kind === 'tile') {
      currentTileIdx = action.index;
      tileHeaderButton(`[data-tile-index="${action.index}"]`)?.focus();
    } else if (action.kind === 'exit-focus') {
      setFocusedTile(null);
    } else {
      onSelectPage?.(action.pageId);
      // An empty page has no tile 0: fall back to its page tab (or the stage) so `[`/`]` keep working.
      void tick().then(() => {
        if (!sectionEl?.contains(document.activeElement)) focusStage(0);
      });
    }
  }

  function handleStageFocusIn(event: FocusEvent) {
    // Any control inside a tile (not just its header) makes that tile the roving Tab target.
    const index = tileIndexFromTarget(event.target);
    if (index !== null) currentTileIdx = index;
    if (pendingRefocus && tileIdFromTarget(event.target) !== pendingRefocus.instanceId) pendingRefocus = null;
  }

  $effect(() => {
    const el = sectionEl;
    if (!el) return;
    el.addEventListener('keydown', handleStageKeydown);
    el.addEventListener('focusin', handleStageFocusIn);
    return () => {
      el.removeEventListener('keydown', handleStageKeydown);
      el.removeEventListener('focusin', handleStageFocusIn);
    };
  });

  function moveBy(instanceId: string, delta: -1 | 1) {
    const ids = tiles.map((t) => t.instanceId);
    const idx = ids.indexOf(instanceId);
    if (idx < 0) return;
    const nextIdx = idx + delta;
    if (nextIdx < 0 || nextIdx >= ids.length) return;
    const reordered = [...ids];
    const [moved] = reordered.splice(idx, 1);
    reordered.splice(nextIdx, 0, moved);
    onReorder(reordered);
  }

  function handleDragStart(instanceId: string, event: DragEvent) {
    draggingId = instanceId;
    if (event.dataTransfer) {
      event.dataTransfer.effectAllowed = 'move';
      event.dataTransfer.setData('application/x-ara-canvas-tile', instanceId);
    }
  }

  function handleDragOver(instanceId: string, event: DragEvent) {
    if (!draggingId || draggingId === instanceId) return;
    event.preventDefault();
    dragOverId = instanceId;
  }

  function handleDrop(targetId: string, event: DragEvent) {
    event.preventDefault();
    const src = draggingId;
    draggingId = null;
    dragOverId = null;
    if (!src || src === targetId) return;
    const ids = tiles.map((t) => t.instanceId);
    const fromIdx = ids.indexOf(src);
    const toIdx = ids.indexOf(targetId);
    if (fromIdx < 0 || toIdx < 0) return;
    const reordered = [...ids];
    const [moved] = reordered.splice(fromIdx, 1);
    reordered.splice(toIdx, 0, moved);
    onReorder(reordered);
  }

  function handleDragEnd() {
    draggingId = null;
    dragOverId = null;
  }
</script>

<section
  bind:this={sectionEl}
  class="stage-pane"
  data-stage-mode={mode}
  data-has-header={showStageHeader}
  data-has-page-bar={showPageBar}
  aria-label="Canvas workspace"
  tabindex="-1"
>
  {#if showStageHeader}
  <header class="stage-header">
    <div class="stage-header-left">
      <Icon name="layout-dashboard" size={14} />
      <h2 class="stage-title">Canvas</h2>
      <span class="stage-count">{totalTileCount}</span>
      {#if layout.userArranged}
        <button
          type="button"
          class="stage-chip-btn"
          onclick={onResetLayout}
          title="You arranged these tiles. Click to let the agent arrange Canvas again."
        >
          <Icon name="refresh-cw" size={11} />
          <span>Auto-arrange</span>
        </button>
      {/if}
    </div>

    {#if mode === 'tabs'}<CanvasToolsToggle label="Canvas tools" />{/if}
    <div class="stage-header-right">
      {#if !showPageBar && onCreatePage}
        <button
          type="button"
          class="stage-chip-btn"
          onclick={() => pageTabs?.startCreatePage()}
          title="Add another page to this Canvas"
        >
          <Icon name="plus" size={12} />
          <span>Page</span>
        </button>
      {/if}
      <CanvasTemplatePicker {mode} {templates} {totalTileCount} {onApplyTemplate} {onRefreshTemplates} />
      {#if hasSaveableTiles && onOpenSaveTemplate}
        <button
          type="button"
          class="stage-chip-btn"
          onclick={onOpenSaveTemplate}
          title="Save current Canvas as a reusable template"
        >
          <Icon name="download" size={12} />
          <span>Save</span>
        </button>
      {/if}
      {#if focusedTile}
        <button
          type="button"
          class="stage-chip-btn"
          onclick={() => setFocusedTile(null)}
          aria-label="Exit focused tile view"
        >
          <Icon name="minimize-2" size={12} />
          <span>All tiles</span>
        </button>
      {/if}
      {#if onToggleFollowAgent}
        <button
          type="button"
          class="stage-chip-btn"
          data-active={followAgent ? 'true' : undefined}
          aria-pressed={followAgent}
          onclick={onToggleFollowAgent}
          title={followAgent
            ? 'Following agent across Canvas pages (click to pause)'
            : 'Click to follow the agent across Canvas pages'}
        >
          <span class="follow-dot" data-active={followAgent ? 'true' : undefined} aria-hidden="true"></span>
          <span>Follow</span>
        </button>
      {/if}
      {#if onToggleAppLayout}
        <button
          type="button"
          class="stage-chip-btn"
          data-active={isAppLayout ? 'true' : undefined}
          aria-pressed={isAppLayout}
          onclick={onToggleAppLayout}
          title={isAppLayout ? 'Switch back to chat-first layout' : 'Switch to Canvas-first App mode'}
        >
          <Icon name={isAppLayout ? 'panel-right' : 'maximize-2'} size={12} />
          <span>{isAppLayout ? 'Chat mode' : 'App mode'}</span>
        </button>
      {/if}
      {#if mode === 'app' && onToggleCopilot}
        <button
          type="button"
          class="stage-chip-btn"
          data-active={copilotOpen ? 'true' : undefined}
          aria-expanded={copilotOpen}
          onclick={onToggleCopilot}
          title={copilotOpen ? 'Hide Ara copilot rail' : 'Open Ara copilot rail'}
        >
          <Icon name="sparkles" size={12} />
          <span>Copilot</span>
        </button>
      {/if}
      {#if mode === 'split'}
        <button
          type="button"
          class="icon-btn stage-close-btn"
          onclick={onClose}
          title="Collapse Canvas"
          aria-label="Collapse Canvas"
        >
          <Icon name="x" size={15} />
        </button>
      {/if}
    </div>
  </header>
  {/if}

  <CanvasPageTabs
    bind:this={pageTabs} bind:creatingPage bind:renamingPageId
    {mode} {showPageBar} {effectivePages} {activePage} {unreadByPage}
    {onSelectPage} {onCreatePage} {onRenamePage} {onReorderPages} {onRemovePage}
  />
  <div class="stage-scroll">
    {#if tiles.length === 0}
      <div class="stage-empty">
        <Icon name="layout-dashboard" size={24} />
        <p>No live tiles on Canvas yet.</p>
        <span class="stage-empty-sub">Pin any inline card or ask Ara to build a live view here.</span>
        {#if readyTemplates.length > 0 && onApplyTemplate}
          <div class="empty-templates">
            {#each readyTemplates.slice(0, 6) as tpl (tpl.name)}
              <button
                type="button"
                class="stage-chip-btn empty-tpl-btn"
                onclick={() => onApplyTemplate?.(tpl.name)}
              >
                <Icon name="app-window" size={12} />
                <span>{tpl.title}</span>
              </button>
            {/each}
          </div>
        {/if}
      </div>
    {:else if focusedTile}
      {@const focusedAct = activityByInstance[focusedTile.instanceId]}
      <CanvasTile
        focused tile={focusedTile} tileAct={focusedAct} {highlightedId}
        {getCustomRenderer} {customVersion} onFocusTile={setFocusedTile} onDismissTile={dismissTile}
        {onAction} {onDataChange} {onCopied}
      />
    {:else}
      <div class="stage-grid">
        {#each tiles as tile, idx (tile.instanceId)}
          {@const tileAct = activityByInstance[tile.instanceId]}
          <CanvasTile
            {tile} {tileAct} {highlightedId} {draggingId} {dragOverId}
            {effectivePages} {activePage} {idx} tileCount={tiles.length}
            headerTabIndex={idx === rovingTileIdx ? 0 : -1}
            {getCustomRenderer} {customVersion} onFocusTile={setFocusedTile} onDismissTile={dismissTile}
            {onAction} {onDataChange} {onCopied} onMoveTileToPage={onMoveTileToPage ? moveTileToPage : undefined} {onResizeTile}
            {moveBy} {handleDragOver} {handleDragStart} {handleDrop} {handleDragEnd}
          />
        {/each}
      </div>
    {/if}
  </div>
</section>

<style>
  .stage-pane {
    display: grid;
    grid-template-rows: auto minmax(0, 1fr);
    min-inline-size: 0;
    min-block-size: 0;
    block-size: 100%;
    background: color-mix(in srgb, var(--canvas) 94%, var(--surface));
    container: stage / inline-size;
    contain: layout style;
  }

  .stage-pane[data-has-header='true'][data-has-page-bar='true'] {
    grid-template-rows: auto auto minmax(0, 1fr);
  }

  .stage-pane[data-has-header='false'][data-has-page-bar='false'] {
    grid-template-rows: minmax(0, 1fr);
  }

  @media (prefers-reduced-motion: no-preference) {
    .stage-pane[data-stage-mode='split'] {
      animation: stage-enter var(--dur-2) var(--ease-out) both;
    }
  }

  @keyframes stage-enter {
    from {
      opacity: 0;
      transform: translateX(-14px);
    }
    to {
      opacity: 1;
      transform: translateX(0);
    }
  }

  .stage-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    min-block-size: var(--h-topbar);
    padding-inline: max(var(--sp-3), env(safe-area-inset-left, 0px))
      max(var(--sp-3), env(safe-area-inset-right, 0px));
    border-block-end: 1px solid var(--border-faint);
    background: var(--canvas);
  }

  .stage-header-left,
  .stage-header-right {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    min-inline-size: 0;
  }

  .stage-title {
    margin: 0;
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text);
  }

  .stage-count {
    font-size: var(--text-2xs);
    font-weight: 600;
    padding: 0.08rem 0.42rem;
    border-radius: var(--r-full);
    background: var(--surface-raised);
    border: 1px solid var(--border-faint);
    color: var(--text-muted);
  }

  .stage-chip-btn {
    display: inline-flex;
    flex-shrink: 0;
    align-items: center;
    gap: 0.3rem;
    white-space: nowrap;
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

  .stage-scroll {
    overflow-y: auto;
    overflow-x: hidden;
    overscroll-behavior: contain;
    scrollbar-gutter: stable;
    scroll-padding-bottom: 1.5rem;
    padding-block: var(--sp-4);
    padding-inline: max(var(--sp-4), env(safe-area-inset-left, 0px))
      max(var(--sp-4), env(safe-area-inset-right, 0px));
    min-block-size: 0;
  }

  .stage-empty {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: var(--sp-2);
    min-block-size: 16rem;
    text-align: center;
    color: var(--text-muted);
  }

  .stage-empty p {
    margin: 0;
    font-size: var(--text-sm);
    font-weight: 500;
    color: var(--text);
  }

  .stage-empty-sub {
    font-size: var(--text-xs);
    max-inline-size: 24rem;
  }

  .stage-grid {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: var(--sp-3);
    align-items: start;
  }
  @container stage (inline-size >= 36rem) {
    .stage-grid {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
  }

  .empty-templates {
    display: flex;
    flex-wrap: wrap;
    justify-content: center;
    gap: var(--sp-2);
    margin-top: var(--sp-3);
    max-inline-size: 28rem;
  }

  .empty-tpl-btn {
    padding-inline: var(--sp-2h);
  }

  @container stage (inline-size < 40rem) {
    /* Narrow (phone / coarse-pointer) stages: title and controls wrap onto separate rows when
     * needed, and the control row scrolls horizontally instead of overflowing the pane. */
    .stage-header {
      min-block-size: 2.35rem;
      flex-wrap: wrap;
      row-gap: var(--sp-1);
      padding-block: 0;
    }

    /* Controls always take their own row, flush-left with the "Canvas" heading above it. */
    .stage-header-right {
      flex: 1 1 100%;
      justify-content: flex-start;
      overflow-x: auto;
      overscroll-behavior-inline: contain;
      scrollbar-width: none;
      max-inline-size: 100%;
    }

    .stage-header-right::-webkit-scrollbar {
      display: none;
    }

    .stage-scroll {
      padding-block: var(--sp-2);
      padding-inline: max(var(--sp-2h), env(safe-area-inset-left, 0px))
        max(var(--sp-2h), env(safe-area-inset-right, 0px));
    }

    .stage-grid {
      gap: var(--sp-2);
    }
  }

  @media (pointer: coarse) {

    .stage-close-btn {
      inline-size: var(--target-size);
      block-size: var(--target-size);
      min-inline-size: var(--target-size);
      min-block-size: var(--target-size);
    }

    .stage-chip-btn {
      min-block-size: var(--target-size);
    }
  }

  .stage-chip-btn[data-active='true'] {
    border-color: color-mix(in srgb, var(--accent) 60%, var(--border));
    background: color-mix(in srgb, var(--accent) 14%, transparent);
    color: var(--text);
  }

  .follow-dot {
    inline-size: 6px;
    block-size: 6px;
    border-radius: 999px;
    background: var(--text-muted);
    opacity: 0.45;
  }

  .follow-dot[data-active='true'] {
    background: var(--accent);
    opacity: 1;
  }
</style>
