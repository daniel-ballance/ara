<script lang="ts">
  import { formatPrettyModel, formatTokens } from '../lib/format';
  import {
    COARSE_POINTER_MEDIA_QUERY,
    captureOpener,
    isCoarsePointer,
    restoreOpener,
    watchMedia,
    attachBackdropLightDismiss,
  } from '../lib/sheet';
  import type { ModelChoice } from '../lib/types';
  import Icon from './Icon.svelte';

  interface Props {
    open: boolean;
    activeModel: string;
    models: ModelChoice[];
    loading: boolean;
    error?: string | null;
    onRetry?: () => void;
    onClose: () => void;
    onSelect: (modelRef: string) => Promise<boolean>;
  }

  let { open, activeModel, models, loading, error, onRetry, onClose, onSelect }: Props = $props();

  let dialogEl: HTMLDialogElement | undefined = $state();
  let filterEl: HTMLInputElement | undefined = $state();
  let filterText = $state('');
  let failed = $state(false);
  let switching = $state(false);
  let coarsePointer = $state(isCoarsePointer());
  let openerEl: HTMLElement | null = null;

  $effect(() => {
    return watchMedia(COARSE_POINTER_MEDIA_QUERY, (matches) => {
      coarsePointer = matches;
    });
  });

  $effect(() => {
    if (!dialogEl) return;
    return attachBackdropLightDismiss(dialogEl);
  });

  $effect(() => {
    if (!dialogEl) return;
    if (open && !dialogEl.open) {
      filterText = '';
      failed = false;
      openerEl = captureOpener();
      dialogEl.showModal();
      if (!isCoarsePointer()) {
        queueMicrotask(() => filterEl?.focus());
      }
    } else if (!open && dialogEl.open) {
      dialogEl.close();
    }
  });

  const filteredModels = $derived.by(() => {
    const q = filterText.trim().toLowerCase();
    if (!q) return models;
    return models.filter((m) => {
      const pretty = formatPrettyModel(m.model_ref, m.display_name).toLowerCase();
      return (
        pretty.includes(q) ||
        m.model_ref.toLowerCase().includes(q) ||
        m.provider.toLowerCase().includes(q) ||
        (m.source ?? '').toLowerCase().includes(q)
      );
    });
  });

  function handleClose() {
    if (dialogEl) dialogEl.returnValue = '';
    const opener = openerEl;
    openerEl = null;
    onClose();
    queueMicrotask(() => restoreOpener(opener, dialogEl));
  }

  async function pick(ref: string) {
    const trimmed = ref.trim();
    if (!trimmed || switching) return;
    switching = true;
    failed = false;
    try {
      if (await onSelect(trimmed)) dialogEl?.close();
      else failed = true;
    } catch {
      failed = true;
    } finally {
      switching = false;
    }
  }

  const custom = $derived(filterText.trim());
  function navigate(event: KeyboardEvent) {
    if (event.isComposing || event.keyCode === 229 || switching) return;
    const rows = [...(dialogEl?.querySelectorAll<HTMLButtonElement>('.model-row') ?? [])];
    const index = rows.findIndex(el => el === event.target);
    if (event.key === 'Enter' && event.target === filterEl && custom) {
      event.preventDefault();
      const exact = filteredModels.find(m => m.model_ref.toLowerCase() === custom.toLowerCase());
      if (exact) void pick(exact.model_ref);
      else if (filteredModels.length) void pick(filteredModels[0].model_ref);
      else if (/^[^:\s]+:\S+$/.test(custom)) void pick(custom);
    }
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    event.preventDefault();
    if (index < 0) rows[event.key === 'ArrowDown' ? 0 : rows.length - 1]?.focus();
    else (rows[index + (event.key === 'ArrowDown' ? 1 : -1)] ?? filterEl)?.focus();
  }
</script>

<dialog
  bind:this={dialogEl}
  class="modal-dialog mobile-sheet"
  closedby="any"
  aria-labelledby="model-dialog-title"
  onclose={handleClose}
>
  <!-- svelte-ignore a11y_autofocus -->
  <header
    class="dialog-header"
    tabindex="-1"
    data-sheet-focus-root=""
    autofocus={coarsePointer ? true : undefined}
  >
    <h2 id="model-dialog-title">Switch model</h2>
    <button
      type="button"
      class="icon-btn"
      onclick={() => dialogEl?.close()}
      aria-label="Close"
    >
      <Icon name="x" size={16} />
    </button>
  </header>

  <div class="dialog-search-bar">
    <label for="model-filter-input" class="field-label">Find a model or enter a custom reference</label>
    <div class="search-input-wrap">
      <input
        bind:this={filterEl}
        id="model-filter-input"
        type="text"
        role="searchbox"
        inputmode="search"
        enterkeyhint="search"
        autocomplete="off"
        spellcheck={false}
        class="field-input model-filter-input"
        bind:value={filterText}
        onkeydown={navigate}
        oninput={() => failed = false}
        placeholder="Search models or enter provider:model…"
      />
      {#if filterText.length > 0}
        <button
          type="button"
          class="icon-btn search-clear-btn"
          onclick={() => {
            filterText = '';
            filterEl?.focus();
          }}
          aria-label="Clear model filter"
          title="Clear model filter"
        >
          <Icon name="circle-x" size={14} />
        </button>
      {/if}
    </div>
  </div>

  <div class="dialog-body">
    {#if failed}<p role="alert">Could not switch models. Check the reference and provider access.</p>{/if}
    {#if error}
      <p role="alert">{error} <button type="button" class="btn btn-ghost btn-sm" onclick={onRetry}>Retry</button></p>
    {/if}
    {#if custom && !filteredModels.some(m => m.model_ref === custom) && (custom.includes(':') || !filteredModels.length)}
      <button class="btn btn-ghost custom" type="button" disabled={switching} onclick={() => void pick(custom)}>Use “{custom}”</button>
    {/if}
    {#if switching}<p role="status" class="muted-note">Switching model…</p>{/if}
    <div class="model-list" aria-busy={switching || loading} role="region" aria-label="Available models">
      {#if loading && models.length === 0}
        <p class="muted-note">Discovering signed-in provider models…</p>
      {:else if filteredModels.length === 0}
        <p class="muted-note">No matching models. You can use a custom reference.</p>
      {:else}
        {#each filteredModels as m (m.model_ref)}
          {@const current = m.model_ref === activeModel}
          {@const pretty = formatPrettyModel(m.model_ref, m.display_name)}
          <button
            type="button"
            class="model-row"
            data-current={current}
            aria-current={current ? 'true' : undefined}
            onkeydown={navigate}
            disabled={switching}
            onclick={() => void pick(m.model_ref)}
          >
            <span class="model-row-left">
              <span class="model-check" aria-hidden="true">
                {#if current}
                  <Icon name="check" size={14} />
                {/if}
              </span>
              <span class="model-identity">
                <span class="model-pretty">{pretty}</span>
                <span class="model-ref">{m.model_ref}{m.source === 'subscription' ? ' · Subscription' : m.source === 'api-key' ? ' · API key' : ''}</span>
              </span>
            </span>
            <span class="model-row-right">
              {#if m.context_window}
                <span class="model-meta">{formatTokens(m.context_window)}</span>
              {/if}
            </span>
          </button>
        {/each}
      {/if}
    </div>

  </div>
</dialog>

<style>
  .dialog-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    min-block-size: 3rem;
    padding-inline: var(--sp-4) var(--sp-3);
    border-block-end: 1px solid var(--border-faint);
    flex-shrink: 0;
  }

  .dialog-header h2 {
    font-size: var(--text-base);
    font-weight: 600;
  }

  .dialog-search-bar {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
    padding: var(--sp-3) var(--sp-4) var(--sp-2);
    border-block-end: 1px solid var(--border-faint);
    flex-shrink: 0;
  }

  .search-input-wrap {
    position: relative;
    display: flex;
    align-items: center;
  }

  .model-filter-input {
    padding-inline-end: 2.5rem;
  }

  .model-filter-input::-webkit-search-cancel-button {
    -webkit-appearance: none;
    appearance: none;
  }

  .search-clear-btn {
    position: absolute;
    inset-inline-end: 2px;
  }

  .dialog-body {
    flex: 1;
    min-block-size: 0;
    padding: var(--sp-2) var(--sp-4) var(--sp-4);
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    overflow-y: auto;
    overscroll-behavior-y: contain;
  }

  .custom { white-space: normal; overflow-wrap: anywhere; block-size: auto; }
  [role='alert'] { margin: 0; font-size: var(--text-sm); color: var(--err-text); }

  .field-label {
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--text-muted);
  }

  .model-list {
    flex: 1 1 auto;
    min-block-size: 5.5rem;
    max-block-size: min(18rem, calc(var(--vv-height, 100dvh) - 14rem));
    display: flex;
    flex-direction: column;
    gap: 1px;
    overflow-y: auto;
    overscroll-behavior-y: contain;
  }

  /* Compact header/chrome while the touch keyboard is open so filtered models stay visible */
  :global(:root[data-keyboard-open='true']) .dialog-header,
  :global(:root[data-vv-pinned='true']) .dialog-header {
    min-block-size: 2.5rem;
  }

  :global(:root[data-keyboard-open='true']) .dialog-search-bar,
  :global(:root[data-vv-pinned='true']) .dialog-search-bar {
    padding: var(--sp-2) var(--sp-3);
    gap: var(--sp-1);
  }

  :global(:root[data-keyboard-open='true']) .dialog-body,
  :global(:root[data-vv-pinned='true']) .dialog-body {
    padding: var(--sp-2) var(--sp-3);
    gap: var(--sp-2);
  }

  :global(:root[data-keyboard-open='true']) .model-list,
  :global(:root[data-vv-pinned='true']) .model-list {
    max-block-size: none;
  }

  .model-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-3);
    min-block-size: max(2.25rem, var(--target-size));
    padding-inline: var(--sp-2) var(--sp-3);
    border: 0;
    border-radius: var(--r-md);
    background: transparent;
    text-align: start;
    cursor: pointer;
    transition: background-color var(--dur-1) var(--ease-out);
  }

  @media (hover: hover) {
    .model-row:hover:not(:disabled) {
      background: var(--wash-hover);
    }
  }

  .model-row:active:not(:disabled) {
    background: var(--wash-press);
  }

  .model-row[data-current='true'] {
    background: var(--accent-surface);
  }

  .model-row-left {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    min-inline-size: 0;
  }

  .model-check {
    inline-size: 1rem;
    display: grid;
    place-items: center;
    color: var(--accent-text);
    flex-shrink: 0;
  }

  .model-identity {
    display: flex;
    flex-direction: column;
    min-inline-size: 0;
    padding-block: 3px;
  }

  .model-pretty {
    font-size: var(--text-sm);
    font-weight: 500;
    color: var(--text);
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .model-ref {
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text-muted);
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .model-row-right {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-2);
    flex-shrink: 0;
  }

  .model-meta {
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .muted-note {
    margin: var(--sp-2) 0;
    color: var(--text-muted);
    font-size: var(--text-sm);
  }
</style>
