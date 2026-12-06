<script lang="ts">
  import { captureOpener, isCoarsePointer, restoreOpener } from '../lib/sheet';
  import { attachBackdropLightDismiss } from '../lib/timeline';
  import type { CanvasPage, CanvasTemplateSummary, SaveCanvasTemplateInput } from '../lib/types';
  import Icon from './Icon.svelte';

  interface Props {
    open: boolean;
    tileCount: number;
    pages?: CanvasPage[];
    activePageId?: string;
    existingTemplates: CanvasTemplateSummary[];
    onClose: () => void;
    onSave: (input: SaveCanvasTemplateInput) => Promise<boolean>;
  }

  let {
    open,
    tileCount,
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
  let includeData = $state(true);
  let saveScopePages = $state<'all' | 'current'>('all');
  let overwrite = $state(false);
  let submitting = $state(false);
  let errorText = $state<string | null>(null);
  let openerEl: HTMLElement | null = null;

  const activePage = $derived(pages.find((p) => p.id === activePageId) ?? pages[0]);
  const hasMultiplePages = $derived(pages.length > 1);

  const normalizedSlug = $derived(
    nameInput
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9_-]+/g, '-')
      .replace(/^-+|-+$/g, ''),
  );
  const slugValid = $derived(/^[a-z0-9][a-z0-9_-]{0,63}$/.test(normalizedSlug));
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
        errorText = null;
        overwrite = false;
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
    if (open) onClose();
    queueMicrotask(() => restoreOpener(opener, dialogEl));
  }

  async function handleSubmit(event: SubmitEvent) {
    event.preventDefault();
    if (!canSubmit) return;
    submitting = true;
    errorText = null;
    try {
      const ok = await onSave({
        name: normalizedSlug,
        title: titleInput.trim() || undefined,
        description: descriptionInput.trim(),
        scope,
        pageId: hasMultiplePages && saveScopePages === 'current' ? activePage?.id : undefined,
        includeData,
        overwrite,
      });
      if (ok) {
        nameInput = '';
        titleInput = '';
        descriptionInput = '';
        overwrite = false;
        dialogEl?.close();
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
  class="save-template-dialog"
  closedby="any"
  aria-labelledby="save-canvas-template-title"
  onclose={handleDialogClose}
>
  <form class="dlg-form" onsubmit={handleSubmit}>
    <header class="dlg-head">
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

    <div class="dlg-body">
      <p class="dlg-intro">
        Export {tileCount === 1 ? 'this Canvas tile' : `these ${tileCount} Canvas tiles`} as a reusable
        YAML template.
      </p>

      <div class="field-row">
        <label class="field-label" for="tpl-slug-input">Template name (slug)</label>
        <!-- svelte-ignore a11y_autofocus -->
        <input
          bind:this={nameInputEl}
          id="tpl-slug-input"
          type="text"
          class="text-input"
          bind:value={nameInput}
          placeholder="e.g. pr-review-board"
          autocomplete="off"
          autofocus
          required
        />
        {#if nameInput.trim() && normalizedSlug && normalizedSlug !== nameInput.trim()}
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
        <div class="segmented-row">
          <button
            type="button"
            class="seg-btn"
            aria-pressed={includeData}
            onclick={() => (includeData = true)}
          >
            <span>Snapshot</span>
            <span class="seg-sub">Keep current data</span>
          </button>
          <button
            type="button"
            class="seg-btn"
            aria-pressed={!includeData}
            onclick={() => (includeData = false)}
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
        {submitting ? 'Saving…' : 'Save template'}
      </button>
    </footer>
  </form>
</dialog>

<style>
  .save-template-dialog {
    margin: auto;
    padding: 0;
    inline-size: min(30rem, calc(100vw - 2rem));
    max-block-size: min(86dvh, 42rem);
    border: 1px solid var(--border);
    border-radius: var(--r-xl);
    background: var(--surface-overlay);
    color: var(--text);
    box-shadow: var(--shadow-modal);
    overflow: hidden;
  }

  .save-template-dialog[open] {
    display: flex;
    flex-direction: column;
  }

  .save-template-dialog:modal {
    overscroll-behavior: contain;
  }

  .save-template-dialog::backdrop {
    background: var(--scrim, rgb(0 0 0 / 0.55));
    overflow: hidden;
    overscroll-behavior: contain;
  }

  .dlg-form {
    display: flex;
    flex-direction: column;
    min-block-size: 0;
    max-block-size: inherit;
  }

  .dlg-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    padding: var(--sp-3) var(--sp-4);
    border-bottom: 1px solid var(--border-subtle);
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

  .text-input {
    inline-size: 100%;
    min-block-size: 2.25rem;
    padding: 0 var(--sp-2-5, 0.625rem);
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    background: var(--surface-input, var(--surface));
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
    gap: var(--sp-1-5, 0.375rem);
  }

  .segmented-row {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: var(--sp-2);
  }

  .seg-btn {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 2px;
    padding: var(--sp-2) var(--sp-2-5, 0.625rem);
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
    color: var(--warning, var(--text));
  }

  .dlg-error {
    margin: 0;
    padding: var(--sp-2) var(--sp-3);
    border-radius: var(--r-md);
    background: color-mix(in srgb, var(--danger, #e5484d) 14%, transparent);
    color: var(--danger, #e5484d);
    font-size: var(--text-sm);
  }

  .dlg-foot {
    display: flex;
    justify-content: flex-end;
    gap: var(--sp-2);
    padding: var(--sp-3) var(--sp-4);
    border-top: 1px solid var(--border-subtle);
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
    color: var(--accent-ink, #fff);
  }

  .primary-btn:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }
</style>
