<script lang="ts">
  import type { DirectoryListing } from '../lib/types';
  import Icon from './Icon.svelte';

  interface Props {
    open: boolean;
    onClose: () => void;
    onBrowse: (path?: string | null) => Promise<DirectoryListing>;
    onAdd: (path: string, name?: string, agent?: string) => Promise<unknown>;
  }

  let { open, onClose, onBrowse, onAdd }: Props = $props();

  let dialogEl: HTMLDialogElement | null = null;
  let pathInput = $state('');
  let nameInput = $state('');
  let agentChoice = $state('ara');
  let listing = $state<DirectoryListing | null>(null);
  let loading = $state(false);
  let submitting = $state(false);
  let errorText = $state<string | null>(null);
  let pressedOutside = false;

  async function loadDir(target?: string | null) {
    loading = true;
    errorText = null;
    try {
      const data = await onBrowse(target);
      listing = data;
      pathInput = data.path;
    } catch (err) {
      errorText = err instanceof Error ? err.message : String(err);
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    if (!dialogEl) return;
    if (open) {
      if (!dialogEl.open) {
        dialogEl.showModal();
        void loadDir(pathInput || null);
      }
    } else if (dialogEl.open) {
      dialogEl.close();
    }
  });

  function handleDialogClose() {
    if (dialogEl) dialogEl.returnValue = '';
    if (open) onClose();
  }

  function isOutside(event: PointerEvent): boolean {
    if (!dialogEl) return false;
    const rect = dialogEl.getBoundingClientRect();
    return (
      event.clientX < rect.left ||
      event.clientX > rect.right ||
      event.clientY < rect.top ||
      event.clientY > rect.bottom
    );
  }

  function handlePointerDown(event: PointerEvent) {
    if ('closedBy' in HTMLDialogElement.prototype) return;
    pressedOutside = isOutside(event);
  }

  function handlePointerUp(event: PointerEvent) {
    if ('closedBy' in HTMLDialogElement.prototype) return;
    if (pressedOutside && isOutside(event)) {
      dialogEl?.close();
    }
    pressedOutside = false;
  }

  async function handleSubmit(event: SubmitEvent) {
    event.preventDefault();
    const cleaned = pathInput.trim();
    if (!cleaned || submitting) return;
    submitting = true;
    errorText = null;
    try {
      const res = await onAdd(cleaned, nameInput.trim() || undefined, agentChoice);
      if (res) {
        nameInput = '';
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
  class="add-project-dialog"
  {...{ closedby: 'any' } as Record<string, string>}
  aria-labelledby="add-project-title"
  onclose={handleDialogClose}
  onpointerdown={handlePointerDown}
  onpointerup={handlePointerUp}
>
  <header class="dlg-head">
    <div class="dlg-title-wrap">
      <Icon name="folder-plus" size={16} />
      <h1 id="add-project-title">Add Project Workspace</h1>
    </div>
    <button
      type="button"
      class="icon-btn"
      onclick={() => dialogEl?.close()}
      aria-label="Close add project dialog"
    >
      <Icon name="x" size={15} />
    </button>
  </header>

  <form class="dlg-body" onsubmit={handleSubmit}>
    <div class="field-row">
      <label class="field-label" for="proj-path-input">Folder path</label>
      <div class="path-bar">
        <!-- svelte-ignore a11y_autofocus -->
        <input
          id="proj-path-input"
          type="text"
          class="text-input mono"
          bind:value={pathInput}
          placeholder="/path/to/repo"
          required
          autofocus
        />
        <button
          type="button"
          class="ghost-btn"
          onclick={() => void loadDir(pathInput)}
          disabled={loading}
        >
          Go
        </button>
      </div>
    </div>

    <div class="browser-box" aria-label="Folder browser">
      <div class="browser-bar">
        <span class="browser-cwd">{listing?.path ?? 'Loading folders…'}</span>
        {#if listing?.parent}
          <button
            type="button"
            class="ghost-btn xs"
            onclick={() => void loadDir(listing?.parent)}
          >
            Up ↑
          </button>
        {/if}
      </div>
      {#if loading && !listing}
        <p class="browser-empty">Loading…</p>
      {:else if listing && listing.entries.length === 0}
        <p class="browser-empty">No visible subdirectories.</p>
      {:else if listing}
        <ul class="dir-list">
          {#each listing.entries as entry (entry.path)}
            <li>
              <button
                type="button"
                class="dir-item"
                onclick={() => void loadDir(entry.path)}
              >
                <Icon name={entry.isGit ? 'git-branch' : 'folder'} size={14} />
                <span class="dir-name">{entry.name}</span>
                {#if entry.isGit}
                  <span class="git-tag">git</span>
                {/if}
              </button>
            </li>
          {/each}
        </ul>
      {/if}
    </div>

    <div class="meta-grid">
      <div class="field-row">
        <label class="field-label" for="proj-name-input">Display name (optional)</label>
        <input
          id="proj-name-input"
          type="text"
          class="text-input"
          bind:value={nameInput}
          placeholder="Auto from folder"
        />
      </div>
      <div class="field-row">
        <label class="field-label" for="proj-agent-select">Default agent</label>
        <select id="proj-agent-select" class="text-input" bind:value={agentChoice}>
          <option value="ara">ara (full coding agent)</option>
          <option value="py">py (minimal Pi-style)</option>
          <option value="review">review (hard read-only)</option>
        </select>
      </div>
    </div>

    {#if errorText}
      <p class="dlg-error" role="alert">{errorText}</p>
    {/if}

    <footer class="dlg-foot">
      <button type="button" class="ghost-btn" onclick={() => dialogEl?.close()}>Cancel</button>
      <button type="submit" class="primary-btn" disabled={submitting || !pathInput.trim()}>
        {submitting ? 'Adding…' : 'Add project'}
      </button>
    </footer>
  </form>
</dialog>

<style>
  .add-project-dialog {
    margin: auto;
    padding: 0;
    inline-size: min(34rem, calc(100vw - 2rem));
    max-block-size: min(84dvh, 42rem);
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface);
    color: var(--text);
    box-shadow: var(--shadow-lg, 0 24px 64px rgba(0, 0, 0, 0.45));
    overflow: hidden;
  }

  .add-project-dialog[open] {
    display: flex;
    flex-direction: column;
  }

  .add-project-dialog:modal {
    overscroll-behavior: contain;
  }

  .add-project-dialog::backdrop {
    background: rgba(0, 0, 0, 0.55);
    backdrop-filter: blur(2px);
    overflow: hidden;
    overscroll-behavior: contain;
  }

  .dlg-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: var(--sp-3) var(--sp-4);
    border-bottom: 1px solid var(--border-faint);
  }

  .dlg-title-wrap {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-2);
    color: var(--text);
  }

  .dlg-title-wrap h1 {
    margin: 0;
    font-size: var(--text-md, 0.95rem);
    font-weight: 600;
  }

  .dlg-body {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    padding: var(--sp-4);
    overflow-y: auto;
    min-block-size: 0;
  }

  .field-row {
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
  }

  .field-label {
    font-size: var(--text-2xs);
    font-weight: 500;
    color: var(--text-muted);
  }

  .path-bar {
    display: flex;
    gap: var(--sp-1h);
  }

  .text-input {
    flex: 1;
    min-inline-size: 0;
    block-size: 2rem;
    padding-inline: var(--sp-2h);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--bg);
    color: var(--text);
    font-size: var(--text-sm);
  }

  .text-input.mono {
    font-family: var(--font-mono);
    font-size: var(--text-xs);
  }

  .browser-box {
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--bg);
    display: flex;
    flex-direction: column;
    max-block-size: 14rem;
    overflow: hidden;
  }

  .browser-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    padding: var(--sp-1h) var(--sp-2h);
    border-bottom: 1px solid var(--border-faint);
    background: var(--surface-elevated, var(--surface));
  }

  .browser-cwd {
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text-muted);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .browser-empty {
    margin: 0;
    padding: var(--sp-3);
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .dir-list {
    list-style: none;
    margin: 0;
    padding: var(--sp-1);
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 1px;
  }

  .dir-item {
    all: unset;
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    inline-size: 100%;
    box-sizing: border-box;
    padding: 0.35rem var(--sp-2);
    border-radius: var(--r-sm);
    font-size: var(--text-xs);
    color: var(--text);
    cursor: pointer;
  }

  .dir-item:hover {
    background: var(--wash-hover);
  }

  .dir-name {
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .git-tag {
    font-family: var(--font-mono);
    font-size: 0.65rem;
    color: var(--accent-text);
    background: var(--accent-surface);
    padding: 0.05rem 0.35rem;
    border-radius: var(--r-full);
  }

  .meta-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: var(--sp-2h);
  }

  .dlg-error {
    margin: 0;
    font-size: var(--text-xs);
    color: var(--danger, #f87171);
  }

  .dlg-foot {
    display: flex;
    justify-content: flex-end;
    gap: var(--sp-2);
    padding-top: var(--sp-1);
  }

  .ghost-btn,
  .primary-btn {
    block-size: 2rem;
    padding-inline: var(--sp-3);
    border-radius: var(--r-md);
    font-size: var(--text-xs);
    font-weight: 500;
    cursor: pointer;
    border: 1px solid var(--border);
  }

  .ghost-btn {
    background: transparent;
    color: var(--text-muted);
  }

  .ghost-btn:hover {
    background: var(--wash-hover);
    color: var(--text);
  }

  .ghost-btn.xs {
    block-size: 1.5rem;
    padding-inline: var(--sp-2);
    font-size: var(--text-2xs);
  }

  .primary-btn {
    background: var(--accent);
    border-color: var(--accent);
    color: var(--accent-contrast, #fff);
  }

  .primary-btn:disabled {
    opacity: 0.5;
    cursor: default;
  }
</style>
