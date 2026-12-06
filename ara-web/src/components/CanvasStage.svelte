<script lang="ts">
  import { surfaceRecordToA2UIState, type A2UIActionMessage } from '../lib/a2ui';
  import type { CustomA2UIRenderer } from '../lib/customizations.svelte';
  import type { CanvasActivityEntry } from '../lib/stores/canvasCoDrive';
  import type {
    CanvasLayout,
    CanvasPage,
    CanvasTemplateSummary,
    SurfaceRecord,
    TileSize,
  } from '../lib/types';
  import A2UISurface from './A2UISurface.svelte';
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
  let draggingPageId = $state<string | null>(null);
  let dragOverPageId = $state<string | null>(null);
  let templatePopoverEl: HTMLDivElement | undefined = $state();
  let pageTablistEl: HTMLDivElement | undefined = $state();
  let creatingPage = $state(false);
  let newPageTitle = $state('');
  let newPageInputEl: HTMLInputElement | undefined = $state();
  let renamingPageId = $state<string | null>(null);
  let renameTitle = $state('');
  let renameInputEl: HTMLInputElement | undefined = $state();
  const templatePopoverId = $derived(`canvas-templates-popover-${mode}`);

  const SIZE_CYCLE: TileSize[] = ['compact', 'normal', 'wide'];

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

  function activityLabel(act: CanvasActivityEntry): string {
    const who = act.actor === 'model' ? 'Agent' : 'You';
    if (act.phase === 'running') return `${who} running ${act.tool}…`;
    if (act.phase === 'failed') return `${act.tool} failed`;
    return act.durationMs != null ? `${who} ran ${act.tool} (${act.durationMs}ms)` : `${who} ran ${act.tool}`;
  }

  $effect(() => {
    const curId = activePage?.id;
    if (!curId || !pageTablistEl) return;
    const btn = pageTablistEl.querySelector<HTMLElement>(`[data-page-tab="${CSS.escape(curId)}"]`);
    btn?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  });

  function pickTemplate(name: string, applyMode?: 'replace' | 'append' | 'new_page') {
    templatePopoverEl?.hidePopover?.();
    onApplyTemplate?.(name, applyMode);
  }

  function startCreatePage() {
    renamingPageId = null;
    creatingPage = true;
    newPageTitle = '';
    queueMicrotask(() => newPageInputEl?.focus());
  }

  function submitCreatePage(event?: Event) {
    event?.preventDefault();
    const trimmed = newPageTitle.trim();
    creatingPage = false;
    newPageTitle = '';
    if (trimmed) {
      onCreatePage?.(trimmed, activePage?.id);
    }
  }

  function startRenamePage(page: CanvasPage) {
    creatingPage = false;
    renamingPageId = page.id;
    renameTitle = page.title;
    queueMicrotask(() => {
      renameInputEl?.focus();
      renameInputEl?.select();
    });
  }

  function submitRenamePage(event?: Event) {
    event?.preventDefault();
    const pid = renamingPageId;
    const trimmed = renameTitle.trim();
    renamingPageId = null;
    if (pid && trimmed) {
      onRenamePage?.(pid, trimmed);
    }
  }

  function movePageBy(pageId: string, delta: -1 | 1) {
    const ids = effectivePages.map((p) => p.id);
    const idx = ids.indexOf(pageId);
    const nextIdx = idx + delta;
    if (idx < 0 || nextIdx < 0 || nextIdx >= ids.length) return;
    const reordered = [...ids];
    const [moved] = reordered.splice(idx, 1);
    reordered.splice(nextIdx, 0, moved);
    onReorderPages?.(reordered);
  }

  function handlePageKeydown(event: KeyboardEvent, idx: number) {
    if (effectivePages.length <= 1) return;
    let nextIdx = idx;
    if (event.key === 'ArrowRight') nextIdx = (idx + 1) % effectivePages.length;
    else if (event.key === 'ArrowLeft') nextIdx = (idx - 1 + effectivePages.length) % effectivePages.length;
    else if (event.key === 'Home') nextIdx = 0;
    else if (event.key === 'End') nextIdx = effectivePages.length - 1;
    else return;
    event.preventDefault();
    const target = effectivePages[nextIdx];
    if (!target) return;
    onSelectPage?.(target.id);
    const btn = pageTablistEl?.querySelector<HTMLElement>(
      `[data-page-tab="${CSS.escape(target.id)}"]`,
    );
    btn?.focus();
  }

  function handlePageDragStart(pageId: string, event: DragEvent) {
    draggingPageId = pageId;
    if (event.dataTransfer) {
      event.dataTransfer.effectAllowed = 'move';
      event.dataTransfer.setData('application/x-ara-canvas-page', pageId);
    }
  }

  function handlePageDragOver(pageId: string, event: DragEvent) {
    if (!draggingPageId || draggingPageId === pageId) return;
    event.preventDefault();
    dragOverPageId = pageId;
  }

  function handlePageDrop(targetPageId: string, event: DragEvent) {
    event.preventDefault();
    const src = draggingPageId;
    draggingPageId = null;
    dragOverPageId = null;
    if (!src || src === targetPageId) return;
    const ids = effectivePages.map((p) => p.id);
    const fromIdx = ids.indexOf(src);
    const toIdx = ids.indexOf(targetPageId);
    if (fromIdx < 0 || toIdx < 0) return;
    const reordered = [...ids];
    const [moved] = reordered.splice(fromIdx, 1);
    reordered.splice(toIdx, 0, moved);
    onReorderPages?.(reordered);
  }

  function handlePageDragEnd() {
    draggingPageId = null;
    dragOverPageId = null;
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
  class="stage-pane"
  data-stage-mode={mode}
  data-has-header={showStageHeader}
  data-has-page-bar={showPageBar}
  aria-label="Canvas workspace"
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

    <div class="stage-header-right">
      {#if !showPageBar && onCreatePage}
        <button
          type="button"
          class="stage-chip-btn"
          onclick={startCreatePage}
          title="Add another page to this Canvas"
        >
          <Icon name="plus" size={12} />
          <span>Page</span>
        </button>
      {/if}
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
                    <span class="template-item-title">{tpl.title}</span>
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
          onclick={() => onFocusTile(null)}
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

  {#if showPageBar}
  <div class="stage-page-bar">
    <div
      bind:this={pageTablistEl}
      class="page-tablist"
      role="tablist"
      aria-label="Canvas pages"
    >
      {#each effectivePages as page, pIdx (page.id)}
        {@const isSelected = page.id === activePage?.id}
        {@const unread = unreadByPage[page.id] ?? 0}
        <button
          type="button"
          role="tab"
          id={`canvas-page-tab-${mode}-${page.id}`}
          data-page-tab={page.id}
          class="page-tab"
          aria-selected={isSelected}
          tabindex={isSelected ? 0 : -1}
          draggable={effectivePages.length > 1}
          data-dragging={draggingPageId === page.id || undefined}
          data-drag-over={dragOverPageId === page.id || undefined}
          onclick={() => onSelectPage?.(page.id)}
          ondblclick={() => onRenamePage && startRenamePage(page)}
          onkeydown={(e) => handlePageKeydown(e, pIdx)}
          ondragstart={(e) => handlePageDragStart(page.id, e)}
          ondragover={(e) => handlePageDragOver(page.id, e)}
          ondrop={(e) => handlePageDrop(page.id, e)}
          ondragend={handlePageDragEnd}
        >
          <span class="page-tab-label">{page.title}</span>
          <span class="page-tab-count">{page.order.length}</span>
          {#if unread > 0 && !isSelected}
            <span class="page-tab-unread" aria-label="{unread} unread updates"></span>
          {/if}
        </button>
      {/each}
    </div>

    <div class="page-bar-actions">
      {#if creatingPage}
        <form class="page-inline-form" onsubmit={submitCreatePage}>
          <input
            bind:this={newPageInputEl}
            type="text"
            class="page-inline-input"
            bind:value={newPageTitle}
            placeholder="Page name…"
            aria-label="New page title"
            maxlength="64"
            onkeydown={(e) => {
              if (e.key === 'Escape') creatingPage = false;
            }}
          />
          <button type="submit" class="tile-icon-btn" aria-label="Create page" title="Create page">
            <Icon name="check" size={12} />
          </button>
          <button
            type="button"
            class="tile-icon-btn"
            aria-label="Cancel new page"
            onclick={() => (creatingPage = false)}
          >
            <Icon name="x" size={12} />
          </button>
        </form>
      {:else if renamingPageId !== null}
        <form class="page-inline-form" onsubmit={submitRenamePage}>
          <input
            bind:this={renameInputEl}
            type="text"
            class="page-inline-input"
            bind:value={renameTitle}
            placeholder="Rename page…"
            aria-label="Rename page"
            maxlength="64"
            onkeydown={(e) => {
              if (e.key === 'Escape') renamingPageId = null;
            }}
          />
          <button type="submit" class="tile-icon-btn" aria-label="Save page name" title="Save name">
            <Icon name="check" size={12} />
          </button>
          <button
            type="button"
            class="tile-icon-btn"
            aria-label="Cancel rename"
            onclick={() => (renamingPageId = null)}
          >
            <Icon name="x" size={12} />
          </button>
        </form>
      {:else}
        {#if activePage && onRenamePage}
          <button
            type="button"
            class="tile-icon-btn"
            onclick={() => startRenamePage(activePage)}
            title="Rename page “{activePage.title}”"
            aria-label="Rename page {activePage.title}"
          >
            <Icon name="pencil" size={12} />
          </button>
        {/if}
        {#if effectivePages.length > 1 && activePage && onReorderPages}
          {@const activeIdx = effectivePages.findIndex((p) => p.id === activePage.id)}
          <button
            type="button"
            class="tile-icon-btn"
            disabled={activeIdx <= 0}
            onclick={() => movePageBy(activePage.id, -1)}
            title="Move page left"
            aria-label="Move page {activePage.title} left"
          >
            <Icon name="arrow-left" size={12} />
          </button>
          <button
            type="button"
            class="tile-icon-btn"
            disabled={activeIdx < 0 || activeIdx >= effectivePages.length - 1}
            onclick={() => movePageBy(activePage.id, 1)}
            title="Move page right"
            aria-label="Move page {activePage.title} right"
          >
            <Icon name="arrow-right" size={12} />
          </button>
        {/if}
        {#if effectivePages.length > 1 && activePage && onRemovePage}
          <button
            type="button"
            class="tile-icon-btn"
            onclick={() => onRemovePage?.(activePage.id)}
            title="Close page “{activePage.title}”"
            aria-label="Close page {activePage.title}"
          >
            <Icon name="trash-2" size={12} />
          </button>
        {/if}
        {#if onCreatePage}
          <button
            type="button"
            class="tile-icon-btn"
            onclick={startCreatePage}
            title="Add new page"
            aria-label="Add new Canvas page"
          >
            <Icon name="plus" size={12} />
          </button>
        {/if}
      {/if}
    </div>
  </div>
  {/if}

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
      <article
        class="stage-tile stage-tile-focused"
        data-size="wide"
        data-highlighted={highlightedId === focusedTile.instanceId || undefined}
        data-stale={focusedTile.stale || undefined}
        data-activity-phase={focusedAct?.phase}
        data-activity-actor={focusedAct?.actor}
      >
        <div class="stage-tile-header">
          <h3 class="stage-tile-title">
            {focusedTile.payload.title || focusedTile.surfaceId}
          </h3>
          {#if focusedAct}
            <span
              class="stage-activity-pill"
              data-phase={focusedAct.phase}
              data-actor={focusedAct.actor}
              role="status"
              aria-live="polite"
            >
              {activityLabel(focusedAct)}
            </span>
          {/if}
          {#if focusedTile.ownerKind === 'extension'}
            <span class="stage-badge ext">Ext</span>
          {/if}
          {#if focusedTile.stale}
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
              onclick={() => onDismissTile(focusedTile.instanceId)}
              title="Dismiss tile"
              aria-label="Dismiss {focusedTile.payload.title || focusedTile.surfaceId}"
            >
              <Icon name="x" size={13} />
            </button>
          </div>
        </div>

        <div class="stage-tile-body">
          {#if focusedTile.payload.kind === 'a2ui'}
            <A2UISurface
              surface={surfaceRecordToA2UIState(focusedTile)}
              instanceId={focusedTile.instanceId}
              title={focusedTile.payload.title ?? null}
              stale={focusedTile.stale}
              embedded={true}
              lastInteraction={focusedTile.lastInteraction ?? null}
              {getCustomRenderer}
              {customVersion}
              onAction={(msg) => onAction(focusedTile.instanceId, msg)}
              onDataChange={(_sid, nextModel) => onDataChange(focusedTile.instanceId, nextModel)}
              {onCopied}
            />
          {:else}
            <div class="stage-mcp-placeholder">
              <p class="stage-mcp-uri">{focusedTile.payload.resource_uri}</p>
              <pre class="code-scroll"><code>{JSON.stringify(focusedTile.payload.descriptor ?? {}, null, 2)}</code></pre>
            </div>
          {/if}
        </div>
      </article>
    {:else}
      <div class="stage-grid">
        {#each tiles as tile, idx (tile.instanceId)}
          {@const tileAct = activityByInstance[tile.instanceId]}
          <article
            class="stage-tile"
            data-size={tile.size}
            data-highlighted={highlightedId === tile.instanceId || undefined}
            data-stale={tile.stale || undefined}
            data-activity-phase={tileAct?.phase}
            data-activity-actor={tileAct?.actor}
            data-dragging={draggingId === tile.instanceId || undefined}
            data-drag-over={dragOverId === tile.instanceId || undefined}
            ondragover={(e) => handleDragOver(tile.instanceId, e)}
            ondrop={(e) => handleDrop(tile.instanceId, e)}
            ondragend={handleDragEnd}
          >
            <!-- svelte-ignore a11y_no_static_element_interactions -->
            <div
              class="stage-tile-header"
              draggable="true"
              ondragstart={(e) => handleDragStart(tile.instanceId, e)}
            >
              <span class="stage-drag-handle" aria-hidden="true" title="Drag to reorder">
                <Icon name="grip-vertical" size={12} />
              </span>
              <h3 class="stage-tile-title">
                {tile.payload.title || tile.surfaceId}
              </h3>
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
                {#if tiles.length > 1}
                  <button
                    type="button"
                    class="tile-icon-btn"
                    disabled={idx === 0}
                    onclick={() => moveBy(tile.instanceId, -1)}
                    title="Move earlier"
                    aria-label="Move {tile.payload.title || tile.surfaceId} earlier"
                  >
                    <Icon name="arrow-up" size={12} />
                  </button>
                  <button
                    type="button"
                    class="tile-icon-btn"
                    disabled={idx === tiles.length - 1}
                    onclick={() => moveBy(tile.instanceId, 1)}
                    title="Move later"
                    aria-label="Move {tile.payload.title || tile.surfaceId} later"
                  >
                    <Icon name="arrow-down" size={12} />
                  </button>
                {/if}
                <button
                  type="button"
                  class="tile-size-btn"
                  onclick={() => onResizeTile(tile.instanceId, nextSize(tile.size))}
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
    background: var(--stage-bg, color-mix(in srgb, var(--canvas) 94%, var(--surface)));
    container: stage / inline-size;
    contain: layout style;
  }

  .stage-pane[data-has-header='true'][data-has-page-bar='true'] {
    grid-template-rows: auto auto minmax(0, 1fr);
  }

  .stage-pane[data-has-header='false'][data-has-page-bar='false'] {
    grid-template-rows: minmax(0, 1fr);
  }

  .stage-page-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    min-block-size: 2.25rem;
    padding-inline: max(var(--sp-3), env(safe-area-inset-left, 0px))
      max(var(--sp-3), env(safe-area-inset-right, 0px));
    border-block-end: 1px solid var(--border-faint);
    background: color-mix(in srgb, var(--canvas) 97%, var(--surface));
    min-inline-size: 0;
  }

  .page-tablist {
    display: flex;
    align-items: stretch;
    gap: 0.15rem;
    overflow-x: auto;
    scrollbar-width: none;
    scroll-snap-type: inline proximity;
    min-inline-size: 0;
    flex: 1 1 auto;
  }

  .page-tablist::-webkit-scrollbar {
    display: none;
  }

  .page-tab {
    position: relative;
    flex: none;
    scroll-snap-align: start;
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
    min-block-size: 2.2rem;
    padding: 0 0.65rem;
    border: 0;
    background: transparent;
    color: var(--text-muted);
    font: inherit;
    font-size: var(--text-xs);
    font-weight: 500;
    white-space: nowrap;
    cursor: pointer;
  }

  .page-tab[aria-selected='true'] {
    color: var(--text);
  }

  .page-tab[aria-selected='true']::after {
    content: '';
    position: absolute;
    inset: auto 0.25rem 0;
    border-block-end: 2px solid var(--accent);
  }

  .page-tab[data-dragging='true'] {
    opacity: 0.45;
  }

  .page-tab[data-drag-over='true'] {
    outline: 1px dashed var(--accent);
    outline-offset: -2px;
  }

  .page-tab-count {
    font-size: var(--text-2xs);
    color: var(--text-muted);
    opacity: 0.85;
  }

  .page-tab-unread {
    inline-size: 0.4rem;
    block-size: 0.4rem;
    border-radius: var(--r-full);
    background: var(--accent);
  }

  .page-bar-actions {
    display: flex;
    align-items: center;
    gap: 0.2rem;
    flex: none;
  }

  .page-inline-form {
    display: flex;
    align-items: center;
    gap: 0.25rem;
  }

  .page-inline-input {
    inline-size: 9rem;
    block-size: 1.7rem;
    padding: 0 0.45rem;
    border: 1px solid var(--border);
    border-radius: var(--r-sm, 0.35rem);
    background: var(--surface-input, var(--surface));
    color: var(--text);
    font: inherit;
    font-size: var(--text-xs);
  }

  .tile-page-select {
    max-inline-size: 6.5rem;
    block-size: 1.5rem;
    padding: 0 0.35rem;
    border: 1px solid var(--border-faint);
    border-radius: var(--r-sm, 0.35rem);
    background: var(--surface);
    color: var(--text-muted);
    font: inherit;
    font-size: var(--text-2xs);
    cursor: pointer;
  }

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
    background: var(--surface-hover, color-mix(in srgb, var(--text) 7%, transparent));
    color: var(--text);
  }

  @media (prefers-reduced-motion: no-preference) {
    .stage-pane[data-stage-mode='split'] {
      animation: stage-enter var(--dur-2, 180ms) var(--ease-out, ease-out) both;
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
    min-block-size: var(--h-topbar, 3rem);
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
    background: var(--surface-raised, var(--surface));
    border: 1px solid var(--border-faint);
    color: var(--text-muted);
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

  .stage-scroll {
    overflow-y: auto;
    overflow-x: hidden;
    overscroll-behavior: contain;
    scrollbar-gutter: stable;
    scroll-padding-bottom: 1.5rem;
    padding-block: var(--stage-gap, var(--sp-4));
    padding-inline: max(var(--stage-gap, var(--sp-4)), env(safe-area-inset-left, 0px))
      max(var(--stage-gap, var(--sp-4)), env(safe-area-inset-right, 0px));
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
    gap: var(--stage-gap, var(--sp-3));
    align-items: start;
  }

  /* Lowered from 44rem to 36rem (576px) so unfolded iPhone Duo portrait (669px)
     and mid-width desktop splits get crisp 2-column side-by-side tiles. */
  @container stage (inline-size >= 36rem) {
    .stage-grid {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }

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
    background: color-mix(in srgb, var(--surface-raised, var(--surface)) 55%, transparent);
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
      background: var(--surface-hover, var(--border-faint));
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
    border-bottom: 1px solid var(--border-subtle);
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
    background: var(--surface-hover, color-mix(in srgb, var(--text) 7%, transparent));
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

  .template-item-title {
    font-size: var(--text-sm);
    font-weight: 500;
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

  @container stage (inline-size < 34rem) {
    .stage-header {
      min-block-size: 2.35rem;
    }

    .stage-scroll {
      padding-block: var(--sp-2);
      padding-inline: max(var(--sp-2h), env(safe-area-inset-left, 0px))
        max(var(--sp-2h), env(safe-area-inset-right, 0px));
    }

    .stage-grid {
      gap: var(--sp-2);
    }

    .stage-tile-header {
      min-block-size: 2rem;
    }
  }

  @media (pointer: coarse) {
    .stage-drag-handle {
      display: none;
    }

    .stage-close-btn {
      inline-size: var(--target-size);
      block-size: var(--target-size);
      min-inline-size: var(--target-size);
      min-block-size: var(--target-size);
    }

    .stage-chip-btn {
      min-block-size: var(--target-size);
    }

    .stage-tile-controls {
      gap: 0.25rem;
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

  .stage-tile[data-activity-phase='running'] {
    border-color: var(--accent);
    box-shadow: 0 0 0 1px color-mix(in srgb, var(--accent) 45%, transparent);
  }

  .stage-tile[data-activity-phase='completed'][data-activity-actor='model'] {
    border-color: color-mix(in srgb, var(--success, #22c55e) 55%, var(--border));
  }

  .stage-tile[data-activity-phase='failed'] {
    border-color: color-mix(in srgb, var(--error, #ef4444) 60%, var(--border));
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
    background: color-mix(in srgb, var(--success, #22c55e) 14%, transparent);
    color: var(--success, #22c55e);
  }

  .stage-activity-pill[data-phase='failed'] {
    background: color-mix(in srgb, var(--error, #ef4444) 14%, transparent);
    color: var(--error, #ef4444);
  }

  @media (prefers-reduced-motion: no-preference) {
    .stage-activity-pill[data-phase='running'] {
      animation: stage-activity-pulse 1.6s ease-in-out infinite;
    }

    @keyframes stage-activity-pulse {
      0%, 100% {
        opacity: 1;
      }
      50% {
        opacity: 0.62;
      }
    }
  }
</style>
