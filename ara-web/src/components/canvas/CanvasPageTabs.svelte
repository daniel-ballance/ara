<script lang="ts">
  import CanvasToolsToggle from './CanvasToolsToggle.svelte';
  import Icon from '../Icon.svelte';
  import type { CanvasPage } from '../../lib/types';

  interface Props {
    mode: 'split' | 'tabs';
    effectivePages: CanvasPage[];
    activePage: CanvasPage | undefined;
    unreadByPage: Record<string, number>;
    showPageBar: boolean;
    creatingPage: boolean;
    renamingPageId: string | null;
    onSelectPage?: (pageId: string) => void;
    onCreatePage?: (title: string, afterPageId?: string) => void;
    onRenamePage?: (pageId: string, title: string) => void;
    onReorderPages?: (pageOrder: string[]) => void;
    onRemovePage?: (pageId: string) => void;
  }

  let {
    mode, effectivePages, activePage, unreadByPage, showPageBar,
    creatingPage = $bindable(), renamingPageId = $bindable(),
    onSelectPage, onCreatePage, onRenamePage, onReorderPages, onRemovePage,
  }: Props = $props();

  let draggingPageId = $state<string | null>(null);
  let dragOverPageId = $state<string | null>(null);
  let pageTablistEl: HTMLDivElement | undefined = $state();
  let newPageTitle = $state('');
  let newPageInputEl: HTMLInputElement | undefined = $state();
  let renameTitle = $state('');
  let renameInputEl: HTMLInputElement | undefined = $state();


  export function startCreatePage() {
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
  $effect(() => {
    const curId = activePage?.id;
    if (!curId || !pageTablistEl) return;
    const btn = pageTablistEl.querySelector<HTMLElement>(`[data-page-tab="${CSS.escape(curId)}"]`);
    btn?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  });
</script>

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
        {#if page.order.length > 0}<span class="page-tab-count">{page.order.length}</span>{/if}
        {#if unread > 0 && !isSelected}
          <span class="page-tab-unread" aria-label="{unread} unread updates"></span>
        {/if}
      </button>
    {/each}
  </div>

  {#if !creatingPage && !renamingPageId}
    <CanvasToolsToggle label="Canvas page actions" />
  {/if}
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

<style>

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
    background: var(--surface);
    color: var(--text);
    font: inherit;
    font-size: var(--text-xs);
  }

  .tile-icon-btn {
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
    .tile-icon-btn:hover:not(:disabled) {
      background: var(--surface-raised);
      color: var(--text);
    }
  }

  .tile-icon-btn:active:not(:disabled) {
    background: var(--wash-press);
    color: var(--text);
  }

  .tile-icon-btn:disabled {
    opacity: 0.32;
    cursor: default;
  }

  @container stage (inline-size < 40rem) {
    .stage-page-bar { flex-wrap: wrap; }
    .page-tab { min-block-size: 2.75rem; }
    .page-tablist { max-inline-size: calc(100% - 3.25rem); }
    .page-bar-actions { margin-inline-start: auto; }
  }
</style>
