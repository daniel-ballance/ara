<script lang="ts">
  import { formatPrettyModel } from '../lib/format';
  import { attachBackdropLightDismiss, formatTokens } from '../lib/timeline';
  import type { ModelChoice } from '../lib/types';
  import Icon from './Icon.svelte';

  interface Props {
    open: boolean;
    activeModel: string;
    models: ModelChoice[];
    loading: boolean;
    onClose: () => void;
    onSelect: (modelRef: string) => Promise<boolean>;
  }

  let { open, activeModel, models, loading, onClose, onSelect }: Props = $props();

  let dialogEl: HTMLDialogElement | undefined = $state();
  let filterEl: HTMLInputElement | undefined = $state();
  let filterText = $state('');
  let customRef = $state('');
  let switching = $state(false);

  $effect(() => {
    if (!dialogEl) return;
    return attachBackdropLightDismiss(dialogEl);
  });

  $effect(() => {
    if (!dialogEl) return;
    if (open && !dialogEl.open) {
      filterText = '';
      customRef = '';
      dialogEl.showModal();
      queueMicrotask(() => filterEl?.focus());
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
    onClose();
  }

  async function pick(ref: string) {
    const trimmed = ref.trim();
    if (!trimmed || switching) return;
    switching = true;
    const ok = await onSelect(trimmed);
    switching = false;
    if (ok) dialogEl?.close();
  }

  function handleCustomSubmit(event: SubmitEvent) {
    event.preventDefault();
    void pick(customRef);
  }
</script>

<dialog
  bind:this={dialogEl}
  class="modal-dialog"
  closedby="any"
  aria-labelledby="model-dialog-title"
  onclose={handleClose}
>
  <header class="dialog-header">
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

  <div class="dialog-body">
    <div class="field-group">
      <label for="model-filter-input" class="field-label">Filter discovered models</label>
      <input
        bind:this={filterEl}
        id="model-filter-input"
        type="search"
        class="field-input"
        bind:value={filterText}
        placeholder="Search by provider or model name…"
      />
    </div>

    <div class="model-list" role="region" aria-label="Available models">
      {#if loading && models.length === 0}
        <p class="muted-note">Discovering signed-in provider models…</p>
      {:else if filteredModels.length === 0}
        <p class="muted-note">No matching models. Enter a custom reference below.</p>
      {:else}
        {#each filteredModels as m (m.model_ref)}
          {@const current = m.model_ref === activeModel}
          {@const pretty = formatPrettyModel(m.model_ref, m.display_name)}
          <button
            type="button"
            class="model-row"
            data-current={current}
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
                <span class="model-ref">{m.model_ref}</span>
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

    <form class="custom-model-form" onsubmit={handleCustomSubmit}>
      <label for="custom-model-input" class="field-label">Or enter any model reference</label>
      <div class="inline-row">
        <input
          id="custom-model-input"
          type="text"
          class="field-input"
          bind:value={customRef}
          placeholder="e.g. chatgpt:gpt-6.2-sol or claude:opus"
        />
        <button type="submit" class="btn btn-primary" disabled={!customRef.trim() || switching}>
          Use
        </button>
      </div>
    </form>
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
  }

  .dialog-header h2 {
    font-size: var(--text-base);
    font-weight: 600;
  }

  .dialog-body {
    padding: var(--sp-4);
    display: flex;
    flex-direction: column;
    gap: var(--sp-4);
    overflow-y: auto;
    overscroll-behavior-y: contain;
  }

  .field-group,
  .custom-model-form {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
  }

  .field-label {
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--text-muted);
  }

  .inline-row {
    display: flex;
    gap: var(--sp-2);
  }

  .model-list {
    display: flex;
    flex-direction: column;
    gap: 1px;
    max-block-size: 18rem;
    overflow-y: auto;
    overscroll-behavior-y: contain;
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

  .model-row:hover:not(:disabled) {
    background: var(--wash-hover);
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
