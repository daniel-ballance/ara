<script lang="ts">
  import type { ModelChoice } from '../lib/types';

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
  let filterText = $state('');
  let customRef = $state('');
  let switching = $state(false);

  $effect(() => {
    if (!dialogEl) return;
    if (open && !dialogEl.open) {
      filterText = '';
      customRef = '';
      dialogEl.showModal();
    } else if (!open && dialogEl.open) {
      dialogEl.close();
    }
  });

  const filteredModels = $derived.by(() => {
    const q = filterText.trim().toLowerCase();
    if (!q) return models;
    return models.filter(
      (m) =>
        m.ref.toLowerCase().includes(q) ||
        m.label.toLowerCase().includes(q) ||
        m.provider.toLowerCase().includes(q),
    );
  });

  function handleClose() {
    if (dialogEl) dialogEl.returnValue = '';
    onClose();
  }

  function handleBackdropClick(event: MouseEvent) {
    if (event.target === dialogEl) {
      dialogEl?.close();
    }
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
  aria-labelledby="model-dialog-title"
  onclose={handleClose}
  onclick={handleBackdropClick}
>
  <header class="dialog-header">
    <h1 id="model-dialog-title">Switch model</h1>
    <button type="button" class="btn btn-ghost" onclick={() => dialogEl?.close()} aria-label="Close">
      ✕
    </button>
  </header>

  <div class="dialog-body">
    <div class="field-group">
      <label for="model-filter-input" class="field-label">Filter discovered models</label>
      <input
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
        <p class="muted-note">No matching models. Enter a custom model reference below.</p>
      {:else}
        {#each filteredModels as m (m.ref)}
          {@const current = m.ref === activeModel}
          <button
            type="button"
            class="model-row"
            data-current={current}
            disabled={switching}
            onclick={() => void pick(m.ref)}
          >
            <span class="model-row-main">
              <span class="model-ref">{m.ref}</span>
              {#if m.description}
                <span class="model-desc">{m.description}</span>
              {/if}
            </span>
            <span class="model-badges">
              <span class="chip" data-tone={current ? 'accent' : 'muted'}>
                {current ? 'Active' : m.provider}
              </span>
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
    padding: 0.85rem 1rem;
    border-block-end: 1px solid var(--border);
  }

  .dialog-header h1 {
    font-size: 1.05rem;
    font-weight: 650;
  }

  .dialog-body {
    padding: 0.95rem 1rem 1rem;
    display: flex;
    flex-direction: column;
    gap: 0.85rem;
    overflow-y: auto;
  }

  .field-group,
  .custom-model-form {
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
  }

  .field-label {
    font-size: 0.82rem;
    font-weight: 550;
    color: var(--fg-muted);
  }

  .field-input {
    width: 100%;
    padding: 0.45rem 0.65rem;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--bg);
  }

  .inline-row {
    display: flex;
    gap: 0.45rem;
  }

  .model-list {
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
    max-block-size: 18rem;
    overflow-y: auto;
    padding-block: 0.1rem;
  }

  .model-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.6rem;
    padding: 0.55rem 0.7rem;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--bg);
    text-align: start;
    cursor: pointer;
  }

  .model-row:hover:not(:disabled) {
    background: var(--surface-hover);
    border-color: var(--border-strong);
  }

  .model-row[data-current='true'] {
    border-color: var(--accent);
    background: var(--accent-soft);
  }

  .model-row-main {
    display: flex;
    flex-direction: column;
    gap: 0.1rem;
    min-inline-size: 0;
  }

  .model-ref {
    font-family: var(--font-mono);
    font-size: 0.84rem;
    font-weight: 600;
  }

  .model-desc {
    font-size: 0.78rem;
    color: var(--fg-muted);
  }

  .model-badges {
    flex-shrink: 0;
  }

  .muted-note {
    margin: 0.4rem 0;
    color: var(--fg-muted);
    font-size: 0.86rem;
  }
</style>
