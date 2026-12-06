<script lang="ts">
  import { tick } from 'svelte';
  import {
    COARSE_POINTER_MEDIA_QUERY,
    attachBackdropLightDismiss,
    captureOpener,
    isCoarsePointer,
    restoreOpener,
    watchMedia,
  } from '../lib/sheet';
  import { revealEditStep } from '../lib/editReveal';
  import type { EditIndexEntry } from '../lib/timelineRows';
  import Icon from './Icon.svelte';

  interface Props {
    open: boolean;
    overlay?: boolean;
    edits: EditIndexEntry[];
    branch: string | null;
    worktreePath: string | null;
    onClose: () => void;
    onSelectStep: (stepId: string) => void;
  }

  let { open, overlay = false, edits, branch, worktreePath, onClose, onSelectStep }: Props = $props();

  const OVERLAY_MEDIA_QUERY = '(max-width: 72rem)';

  let dialogEl: HTMLDialogElement | undefined = $state();
  let asideEl: HTMLElement | undefined = $state();
  let narrowOrMedium = $state(false);
  let coarsePointer = $state(isCoarsePointer());
  let openerEl: HTMLElement | null = null;
  let inlineOpenerEl: HTMLElement | null = null;
  let wasInlineOpen = false;
  let suppressOpenerRestore = false;

  const useModalDialog = $derived(overlay || narrowOrMedium);

  $effect(() => {
    const unsubOverlay = watchMedia(OVERLAY_MEDIA_QUERY, (matches) => {
      narrowOrMedium = matches;
    });
    const unsubCoarse = watchMedia(COARSE_POINTER_MEDIA_QUERY, (matches) => {
      coarsePointer = matches;
    });
    return () => {
      unsubOverlay();
      unsubCoarse();
    };
  });

  $effect(() => {
    if (!dialogEl) return;
    return attachBackdropLightDismiss(dialogEl);
  });

  $effect(() => {
    if (!dialogEl) return;
    if (open && useModalDialog) {
      if (!dialogEl.open) {
        openerEl = inlineOpenerEl ?? captureOpener();
        dialogEl.showModal();
      }
    } else if (dialogEl.open) {
      dialogEl.close();
    }
  });

  $effect(() => {
    const inlineOpen = open && !useModalDialog;
    if (inlineOpen && !wasInlineOpen) {
      wasInlineOpen = true;
      inlineOpenerEl = openerEl ?? captureOpener();
      void tick().then(() => {
        if (!asideEl) return;
        const focusTarget =
          asideEl.querySelector<HTMLElement>('.file-row, button:not(:disabled)') ?? asideEl;
        focusTarget.focus({ preventScroll: true });
      });
    } else if (!inlineOpen && wasInlineOpen) {
      wasInlineOpen = false;
      const opener = inlineOpenerEl;
      if (!open) {
        inlineOpenerEl = null;
        const closingAside = asideEl;
        queueMicrotask(() => restoreOpener(opener, closingAside));
      }
    }
  });

  function handleDialogClose() {
    if (dialogEl) dialogEl.returnValue = '';
    const opener = openerEl;
    const skipRestore = suppressOpenerRestore;
    suppressOpenerRestore = false;
    openerEl = null;
    if (open && useModalDialog) {
      inlineOpenerEl = null;
      onClose();
    }
    if (!skipRestore) {
      queueMicrotask(() => restoreOpener(opener, dialogEl));
    }
  }

  function handleInlineKeydown(event: KeyboardEvent) {
    if (event.key === 'Escape' && !event.defaultPrevented) {
      event.preventDefault();
      event.stopPropagation();
      onClose();
    }
  }

  async function handleSelectFile(stepId: string) {
    // Close modal/phone sheet FIRST so the diff is immediately visible and scrollable.
    if (useModalDialog && dialogEl?.open) {
      suppressOpenerRestore = true;
      dialogEl.close();
    }
    onSelectStep(stepId);
    await tick();
    revealEditStep(stepId);
  }

  interface AggregatedFile {
    path: string;
    added: number;
    removed: number;
    count: number;
    latestStepId: string;
    proposed: boolean;
  }

  const files = $derived.by((): AggregatedFile[] => {
    const map = new Map<string, AggregatedFile>();
    for (const e of edits) {
      const prev = map.get(e.path);
      if (prev) {
        prev.added += e.added;
        prev.removed += e.removed;
        prev.count += 1;
        prev.latestStepId = e.stepId;
        prev.proposed = prev.proposed && e.proposed;
      } else {
        map.set(e.path, {
          path: e.path,
          added: e.added,
          removed: e.removed,
          count: 1,
          latestStepId: e.stepId,
          proposed: e.proposed,
        });
      }
    }
    return Array.from(map.values());
  });

  const totals = $derived.by(() => {
    let added = 0;
    let removed = 0;
    for (const f of files) {
      added += f.added;
      removed += f.removed;
    }
    return { added, removed };
  });
</script>

{#snippet drawerContent(isModal: boolean)}
  <!-- svelte-ignore a11y_autofocus, a11y_no_noninteractive_tabindex -->
  <header
    class="drawer-head"
    tabindex={isModal ? -1 : undefined}
    data-sheet-focus-root={isModal ? '' : undefined}
    autofocus={isModal && coarsePointer ? true : undefined}
  >
    <div class="drawer-title">
      <Icon name="file-diff" size={14} />
      <span>Changed files</span>
      <span class="drawer-count">{files.length}</span>
    </div>
    <button
      type="button"
      class="icon-btn"
      onclick={() => (isModal ? dialogEl?.close() : onClose())}
      aria-label="Close changed files drawer"
    >
      <Icon name="x" size={15} />
    </button>
  </header>

  {#if branch || worktreePath}
    <div class="drawer-meta">
      {#if branch}
        <span class="meta-pill">
          <Icon name="git-branch" size={11} />
          <span>{branch}</span>
        </span>
      {/if}
      {#if worktreePath}
        <span class="meta-pill" title={worktreePath}>worktree</span>
      {/if}
    </div>
  {/if}

  {#if files.length === 0}
    <p class="drawer-empty">No file edits recorded in this thread yet.</p>
  {:else}
    <div class="drawer-summary">
      <span>{files.length} {files.length === 1 ? 'file' : 'files'}</span>
      <span class="diff-stats">
        {#if totals.added > 0}<span class="stat-add">+{totals.added}</span>{/if}
        {#if totals.removed > 0}<span class="stat-del">−{totals.removed}</span>{/if}
      </span>
    </div>
    <ul class="file-list">
      {#each files as f (f.path)}
        <li>
          <button
            type="button"
            class="file-row"
            onclick={() => void handleSelectFile(f.latestStepId)}
            title="Jump to latest edit of {f.path}"
          >
            <Icon name="file-pen-line" size={13} />
            <span class="file-path">{f.path}</span>
            <span class="diff-stats">
              {#if f.added > 0}<span class="stat-add">+{f.added}</span>{/if}
              {#if f.removed > 0}<span class="stat-del">−{f.removed}</span>{/if}
            </span>
          </button>
        </li>
      {/each}
    </ul>
  {/if}
{/snippet}

{#if open && !useModalDialog}
  <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
  <aside
    bind:this={asideEl}
    class="files-drawer"
    tabindex="-1"
    aria-label="Changed files in thread"
    onkeydown={handleInlineKeydown}
  >
    {@render drawerContent(false)}
  </aside>
{/if}

<dialog
  bind:this={dialogEl}
  class="files-dialog mobile-sheet"
  {...{ closedby: 'any' } as Record<string, string>}
  aria-label="Changed files in thread"
  onclose={handleDialogClose}
>
  {@render drawerContent(true)}
</dialog>

<style>
  .files-drawer {
    display: flex;
    flex-direction: column;
    inline-size: 18.5rem;
    flex-shrink: 0;
    border-inline-start: 1px solid var(--border-faint);
    background: var(--sidebar, var(--surface));
    min-block-size: 0;
    overflow: hidden;
  }

  /* Medium / overlay side-drawer modal (> 34rem); on phones (<= 34rem) sheet.css turns
   * dialog.mobile-sheet into a full-width bottom sheet. */
  @media (width > 34rem) {
    .files-dialog {
      position: fixed;
      inset-block: 0;
      inset-inline-start: auto;
      inset-inline-end: 0;
      margin: 0;
      padding: env(safe-area-inset-top, 0px) env(safe-area-inset-right, 0px)
        env(safe-area-inset-bottom, 0px) 0;
      inline-size: min(22rem, 92vw);
      max-inline-size: 22rem;
      block-size: 100dvh;
      max-block-size: 100dvh;
      border: 0;
      border-inline-start: 1px solid var(--border-faint);
      border-radius: 0;
      background: var(--sidebar, var(--surface));
      color: var(--text);
      box-shadow: var(--shadow-modal);
      overflow: hidden;
      opacity: 0;
      transition-property: opacity, translate, display, overlay;
      transition-duration: var(--dur-3);
      transition-timing-function: var(--ease-out);
      transition-behavior: allow-discrete;
    }

    .files-dialog[open] {
      display: flex;
      flex-direction: column;
      opacity: 1;
      @starting-style {
        opacity: 0;
      }
    }

    @media (prefers-reduced-motion: no-preference) {
      .files-dialog {
        translate: 100% 0;
      }
      .files-dialog[open] {
        translate: 0 0;
        @starting-style {
          translate: 100% 0;
        }
      }
    }
  }

  @media (max-width: 34rem) {
    .files-dialog[open] {
      min-block-size: min(50dvh, 22rem);
    }
  }

  .drawer-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    min-block-size: var(--h-topbar);
    padding-inline: var(--sp-4) var(--sp-3);
    border-bottom: 1px solid var(--border-faint);
    flex-shrink: 0;
  }

  .files-drawer:focus {
    outline: none;
  }

  @media (pointer: coarse) {
    .drawer-head :global(.icon-btn) {
      inline-size: var(--target-size);
      block-size: var(--target-size);
      min-inline-size: var(--target-size);
      min-block-size: var(--target-size);
    }
  }

  .drawer-title {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1h);
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text);
  }

  .drawer-count {
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    padding: 0 0.4rem;
    border-radius: var(--r-full);
    background: var(--wash-hover);
    color: var(--text-muted);
  }

  .drawer-meta {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-1);
    padding: var(--sp-2) var(--sp-4) 0;
    flex-shrink: 0;
  }

  .meta-pill {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    padding: 0.1rem 0.45rem;
    border-radius: var(--r-full);
    background: var(--wash-hover);
    color: var(--text-muted);
  }

  .drawer-summary {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: var(--sp-2) var(--sp-4);
    font-size: var(--text-xs);
    color: var(--text-muted);
    border-bottom: 1px solid var(--border-faint);
    flex-shrink: 0;
  }

  .drawer-empty {
    margin: 0;
    padding: var(--sp-4);
    font-size: var(--text-sm);
    color: var(--text-muted);
  }

  .file-list {
    flex: 1;
    min-block-size: 0;
    list-style: none;
    margin: 0;
    padding: var(--sp-2) var(--sp-3);
    overflow-y: auto;
    overscroll-behavior-y: contain;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }

  .file-row {
    all: unset;
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    inline-size: 100%;
    min-block-size: max(2.15rem, var(--target-size));
    box-sizing: border-box;
    padding: var(--sp-1h) var(--sp-2);
    border-radius: var(--r-md);
    font-size: var(--text-xs);
    color: var(--text);
    cursor: pointer;
    transition: background-color var(--dur-1) var(--ease-out);
  }

  @media (hover: hover) {
    .file-row:hover {
      background: var(--wash-hover);
    }
  }

  .file-row:active {
    background: var(--wash-press);
  }

  .file-row:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
  }

  .file-path {
    flex: 1;
    min-inline-size: 0;
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .diff-stats {
    display: inline-flex;
    gap: 0.35rem;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    flex-shrink: 0;
  }

  .stat-add {
    color: var(--ok-text);
  }

  .stat-del {
    color: var(--err-text);
  }
</style>
