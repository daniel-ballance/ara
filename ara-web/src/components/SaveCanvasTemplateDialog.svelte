<script lang="ts">
  import {
    COARSE_POINTER_MEDIA_QUERY,
    attachBackdropLightDismiss,
    captureOpener,
    isCoarsePointer,
    restoreOpener,
    watchMedia,
  } from '../lib/sheet';
  import type { CanvasPage, CanvasTemplateSummary, SaveCanvasTemplateInput } from '../lib/types';
  import Icon from './Icon.svelte';

  interface Props {
    open: boolean;
    tileCount: number;
    liveTileCount?: number;
    activePageLiveTileCount?: number;
    pages?: CanvasPage[];
    activePageId?: string;
    existingTemplates: CanvasTemplateSummary[];
    onClose: () => void;
    onSave: (input: SaveCanvasTemplateInput) => Promise<boolean>;
  }

  let {
    open,
    tileCount,
    liveTileCount = 0,
    activePageLiveTileCount,
    pages = [],
    activePageId = 'main',
    existingTemplates,
    onClose,
    onSave,
  }: Props = $props();

  let dialogEl: HTMLDialogElement | undefined = $state();
  let nameInputEl: HTMLInputElement | undefined = $state();

  let nameInput = $state('');
  let titleInput = $state('');
  let descriptionInput = $state('');
  let scope = $state<'workspace' | 'user'>('workspace');
  let saveMode = $state<'live_module' | 'snapshot' | 'starter'>('snapshot');
  let saveScopePages = $state<'all' | 'current'>('all');
  let overwrite = $state(false);
  let submitting = $state(false);
  let errorText = $state<string | null>(null);
  let coarsePointer = $state(isCoarsePointer());
  let openerEl: HTMLElement | null = null;

  $effect(() => watchMedia(COARSE_POINTER_MEDIA_QUERY, (matches) => {
    coarsePointer = matches;
  }));

  const activePage = $derived(pages.find((p) => p.id === activePageId) ?? pages[0]);
  const hasMultiplePages = $derived(pages.length > 1);
  const effectiveLiveCount = $derived(
    hasMultiplePages && saveScopePages === 'current'
      ? (activePageLiveTileCount ?? liveTileCount)
      : liveTileCount,
  );
  const canSaveLiveModule = $derived(effectiveLiveCount > 0);

  $effect(() => {
    if (saveMode === 'live_module' && !canSaveLiveModule) {
      saveMode = 'snapshot';
    }
  });

  function resetForm() {
    nameInput = '';
    titleInput = '';
    descriptionInput = '';
    scope = 'workspace';
    saveScopePages = 'all';
    saveMode = liveTileCount > 0 ? 'live_module' : 'snapshot';
    overwrite = false;
    submitting = false;
    errorText = null;
  }

  const normalizedSlug = $derived(
    nameInput
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9_-]+/g, '-')
      .replace(/^-+|-+$/g, ''),
  );
  const slugValid = $derived(/^[a-z0-9][a-z0-9_-]{0,63}$/.test(normalizedSlug));
  // Punctuation-only (e.g. "!!!") or over-long names normalize to an invalid slug: say so inline.
  const slugError = $derived(
    nameInput.trim() && !slugValid
      ? 'Use 1–64 letters, numbers, “-” or “_”, starting with a letter or number.'
      : null,
  );
  const existsInScope = $derived(
    slugValid && existingTemplates.some((t) => t.name === normalizedSlug && t.source === scope),
  );
  const canSubmit = $derived(slugValid && (!existsInScope || overwrite) && !submitting);

  $effect(() => {
    if (!dialogEl) return;
    return attachBackdropLightDismiss(dialogEl);
  });

  $effect(() => {
    if (!dialogEl) return;
    if (open) {
      if (!dialogEl.open) {
        openerEl = captureOpener();
        resetForm();
        dialogEl.showModal();
        if (!isCoarsePointer()) {
          queueMicrotask(() => nameInputEl?.focus());
        }
      }
    } else if (dialogEl.open) {
      dialogEl.close();
    }
  });

  function handleDialogClose() {
    if (dialogEl) dialogEl.returnValue = '';
    const opener = openerEl;
    openerEl = null;
    resetForm();
    if (open) onClose();
    queueMicrotask(() => restoreOpener(opener, dialogEl));
  }

  async function handleSubmit(event: SubmitEvent) {
    event.preventDefault();
    if (!canSubmit) return;
    submitting = true;
    errorText = null;
    try {
      const isLiveModule = saveMode === 'live_module' && canSaveLiveModule;
      const ok = await onSave({
        name: normalizedSlug,
        title: titleInput.trim() || undefined,
        description: descriptionInput.trim(),
        scope,
        pageId: hasMultiplePages && saveScopePages === 'current' ? activePage?.id : undefined,
        includeData: saveMode === 'snapshot',
        liveModule: isLiveModule,
        overwrite,
      });
      if (ok) {
        dialogEl?.close();
      } else {
        errorText = 'The template wasn’t saved. Check your connection or sign-in, then try again.';
      }
    } catch (err) {
      errorText = err instanceof Error ? err.message : String(err);
    } finally {
      submitting = false;
    }
  }
</script>

<dialog
  bind:this={dialogEl}
  class="modal-dialog mobile-sheet save-template-dialog"
  closedby="any"
  aria-labelledby="save-canvas-template-title"
  onclose={handleDialogClose}
>
  <!-- svelte-ignore a11y_autofocus -->
  <header
    class="dlg-head"
    tabindex="-1"
    data-sheet-focus-root=""
    autofocus={coarsePointer ? true : undefined}
  >
    <div class="dlg-head-title">
      <Icon name="layout-dashboard" size={16} />
      <h1 id="save-canvas-template-title">Save Canvas as Template</h1>
    </div>
    <button
      type="button"
      class="icon-btn"
      onclick={() => dialogEl?.close()}
      aria-label="Close dialog"
    >
      <Icon name="x" size={16} />
    </button>
  </header>

  <form class="dlg-form" onsubmit={handleSubmit}>
    <div class="dlg-body">
      <p class="dlg-intro">
        Export {tileCount === 1 ? 'this Canvas tile' : `these ${tileCount} Canvas tiles`} as a reusable
        YAML template.
      </p>

      <div class="field-row">
        <label class="field-label" for="tpl-slug-input">Template name (slug)</label>
        <input
          bind:this={nameInputEl}
          id="tpl-slug-input"
          type="text"
          class="text-input"
          bind:value={nameInput}
          placeholder="e.g. pr-review-board"
          autocomplete="off"
          aria-invalid={slugError ? 'true' : undefined}
          aria-describedby={slugError ? 'tpl-slug-error' : undefined}
          required
        />
        {#if slugError}
          <span id="tpl-slug-error" class="field-error">{slugError}</span>
        {:else if nameInput.trim() && normalizedSlug && normalizedSlug !== nameInput.trim()}
          <span class="field-hint">Saved as <code>{normalizedSlug}.yaml</code></span>
        {/if}
      </div>

      <div class="field-row">
        <label class="field-label" for="tpl-title-input">Display title (optional)</label>
        <input
          id="tpl-title-input"
          type="text"
          class="text-input"
          bind:value={titleInput}
          placeholder="e.g. PR Review Dashboard"
          autocomplete="off"
        />
      </div>

      <div class="field-row">
        <label class="field-label" for="tpl-desc-input">Description (optional)</label>
        <input
          id="tpl-desc-input"
          type="text"
          class="text-input"
          bind:value={descriptionInput}
          placeholder="What this page shows or when Ara should open it"
          autocomplete="off"
        />
      </div>

      <fieldset class="choice-fieldset">
        <legend class="field-label">Save location</legend>
        <div class="segmented-row">
          <button
            type="button"
            class="seg-btn"
            aria-pressed={scope === 'workspace'}
            onclick={() => (scope = 'workspace')}
          >
            <span>Workspace</span>
            <span class="seg-sub">.ara/canvases/</span>
          </button>
          <button
            type="button"
            class="seg-btn"
            aria-pressed={scope === 'user'}
            onclick={() => (scope = 'user')}
          >
            <span>User</span>
            <span class="seg-sub">~/.ara/canvases/</span>
          </button>
        </div>
      </fieldset>

      {#if hasMultiplePages}
        <fieldset class="choice-fieldset">
          <legend class="field-label">Pages to export</legend>
          <div class="segmented-row">
            <button
              type="button"
              class="seg-btn"
              aria-pressed={saveScopePages === 'all'}
              onclick={() => (saveScopePages = 'all')}
            >
              <span>All pages</span>
              <span class="seg-sub">{pages.length} pages · {tileCount} tiles</span>
            </button>
            <button
              type="button"
              class="seg-btn"
              aria-pressed={saveScopePages === 'current'}
              onclick={() => (saveScopePages = 'current')}
            >
              <span>Current page</span>
              <span class="seg-sub">{activePage?.title ?? 'Main'}</span>
            </button>
          </div>
        </fieldset>
      {/if}

      <fieldset class="choice-fieldset">
        <legend class="field-label">Data mode</legend>
        <div class="segmented-row segmented-row-3">
          <button
            type="button"
            class="seg-btn"
            aria-pressed={saveMode === 'live_module'}
            disabled={!canSaveLiveModule}
            title={canSaveLiveModule
              ? 'Save recipes without live tenant data so reopening re-queries upstream sources with 0 LLM calls'
              : 'Requires at least one tile backed by a Query Recipe or on-load MCP binding'}
            onclick={() => (saveMode = 'live_module')}
          >
            <span>Live module</span>
            <span class="seg-sub">
              {canSaveLiveModule ? 'Re-runs live · strips data' : 'No live recipe tiles'}
            </span>
          </button>
          <button
            type="button"
            class="seg-btn"
            aria-pressed={saveMode === 'snapshot'}
            onclick={() => (saveMode = 'snapshot')}
          >
            <span>Snapshot</span>
            <span class="seg-sub">Keep current data</span>
          </button>
          <button
            type="button"
            class="seg-btn"
            aria-pressed={saveMode === 'starter'}
            onclick={() => (saveMode = 'starter')}
          >
            <span>Reusable starter</span>
            <span class="seg-sub">Layout &amp; logic only</span>
          </button>
        </div>
      </fieldset>

      {#if existsInScope}
        <label class="check-field warn-check">
          <input type="checkbox" bind:checked={overwrite} />
          <span>Overwrite existing <code>{normalizedSlug}.yaml</code> in {scope}</span>
        </label>
      {/if}

      {#if errorText}
        <p class="dlg-error" role="alert">{errorText}</p>
      {/if}
    </div>

    <footer class="dlg-foot">
      <button type="button" class="ghost-btn" onclick={() => dialogEl?.close()}>Cancel</button>
      <button type="submit" class="primary-btn" disabled={!canSubmit}>
        {submitting ? 'Saving…' : saveMode === 'live_module' ? 'Save live module' : 'Save template'}
      </button>
    </footer>
  </form>
</dialog>

<style>
  /* Surface, backdrop, open/close motion and the phone bottom sheet come from
   * `dialog.modal-dialog.mobile-sheet` (@layer overlays + sheet.css); only desktop width is set here. */
  @media (width > 34rem) {
    .save-template-dialog {
      inline-size: min(92vw, 30rem);
    }
  }

  .dlg-form {
    display: flex;
    flex-direction: column;
    flex: 1 1 auto;
    min-block-size: 0;
  }

  .dlg-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    padding: var(--sp-3) var(--sp-4);
    border-bottom: 1px solid var(--border-faint);
  }

  .dlg-head-title {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
  }

  .dlg-head-title h1 {
    margin: 0;
    font-size: var(--text-md);
    font-weight: 600;
  }

  .dlg-body {
    display: flex;
    flex-direction: column;
    flex: 1 1 auto;
    min-block-size: 0;
    gap: var(--sp-3);
    padding: var(--sp-4);
    overflow-y: auto;
    overscroll-behavior: contain;
  }

  .dlg-intro {
    margin: 0;
    font-size: var(--text-sm);
    color: var(--text-muted);
  }

  .field-row {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
  }

  .field-label {
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--text-muted);
  }

  .field-hint {
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .field-error {
    font-size: var(--text-xs);
    color: var(--err-text);
  }

  .text-input[aria-invalid='true'] {
    border-color: var(--err);
  }

  .text-input {
    inline-size: 100%;
    min-block-size: 2.25rem;
    padding: 0 var(--sp-2h);
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    background: var(--surface);
    color: var(--text);
    font: inherit;
    font-size: var(--text-sm);
  }

  .text-input:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 1px;
  }

  .choice-fieldset {
    margin: 0;
    padding: 0;
    border: 0;
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
  }

  .segmented-row {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: var(--sp-2);
  }

  .segmented-row-3 {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }

  @media (width <= 30rem) {
    .segmented-row-3 {
      grid-template-columns: minmax(0, 1fr);
    }
  }

  .seg-btn {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 2px;
    padding: var(--sp-2) var(--sp-2h);
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    background: var(--surface);
    color: var(--text);
    font: inherit;
    font-size: var(--text-sm);
    font-weight: 500;
    cursor: pointer;
    text-align: left;
  }

  .seg-btn:disabled {
    opacity: 0.48;
    cursor: not-allowed;
  }

  .seg-btn[aria-pressed='true'] {
    border-color: var(--accent);
    background: color-mix(in srgb, var(--accent) 12%, var(--surface));
  }

  .seg-sub {
    font-size: var(--text-xs);
    font-weight: 400;
    color: var(--text-muted);
  }

  .check-field {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    font-size: var(--text-sm);
  }

  .warn-check {
    color: var(--warning);
  }

  .dlg-error {
    margin: 0;
    padding: var(--sp-2) var(--sp-3);
    border-radius: var(--r-md);
    background: var(--error-surface);
    color: var(--err-text);
    font-size: var(--text-sm);
  }

  .dlg-foot {
    display: flex;
    flex-wrap: wrap;
    justify-content: flex-end;
    gap: var(--sp-2);
    padding: var(--sp-3) var(--sp-4);
    border-top: 1px solid var(--border-faint);
  }

  .ghost-btn,
  .primary-btn {
    min-block-size: 2.125rem;
    padding: 0 var(--sp-3);
    border-radius: var(--r-md);
    font: inherit;
    font-size: var(--text-sm);
    font-weight: 500;
    cursor: pointer;
  }

  .ghost-btn {
    border: 1px solid var(--border);
    background: transparent;
    color: var(--text);
  }

  .primary-btn {
    border: 1px solid transparent;
    background: var(--accent);
    color: var(--accent-ink);
  }

  .primary-btn:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }
</style>
