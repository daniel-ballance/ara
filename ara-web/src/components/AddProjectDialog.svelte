<script lang="ts">
  import {
    COARSE_POINTER_MEDIA_QUERY,
    captureOpener,
    isCoarsePointer,
    restoreOpener,
    watchMedia,
  } from '../lib/sheet';
  import { attachBackdropLightDismiss } from '../lib/timeline';
  import type { DirectoryListing } from '../lib/types';
  import Icon from './Icon.svelte';

  interface Props {
    open: boolean;
    onClose: () => void;
    onBrowse: (path?: string | null) => Promise<DirectoryListing>;
    onAdd: (path: string, name?: string, agent?: string) => Promise<unknown>;
  }

  let { open, onClose, onBrowse, onAdd }: Props = $props();

  let dialogEl: HTMLDialogElement | undefined = $state();
  let pathInputEl: HTMLInputElement | undefined = $state();
  let pathInput = $state('');
  let nameInput = $state('');
  let agentChoice = $state('ara');
  let listing = $state<DirectoryListing | null>(null);
  let loading = $state(false);
  let submitting = $state(false);
  let errorText = $state<string | null>(null);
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
        openerEl = captureOpener();
        dialogEl.showModal();
        if (!isCoarsePointer()) {
          queueMicrotask(() => pathInputEl?.focus());
        }
        void loadDir(pathInput || null);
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
  class="modal-dialog mobile-sheet add-project-dialog"
  {...{ closedby: 'any' } as Record<string, string>}
  aria-labelledby="add-project-title"
  onclose={handleDialogClose}
>
  <!-- svelte-ignore a11y_autofocus -->
  <header
    class="dlg-head"
    tabindex="-1"
    data-sheet-focus-root=""
    autofocus={coarsePointer ? true : undefined}
  >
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

  <form class="dlg-form" onsubmit={handleSubmit}>
    <div class="dlg-scroll">
      <div class="field-row">
        <label class="field-label" for="proj-path-input">Folder path</label>
        <div class="path-bar">
          <input
            bind:this={pathInputEl}
            id="proj-path-input"
            type="text"
            class="text-input mono"
            bind:value={pathInput}
            placeholder="/path/to/repo"
            required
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
          <div class="select-wrap">
            <select id="proj-agent-select" class="select-input" bind:value={agentChoice}>
              <option value="ara">ara (full coding agent)</option>
              <option value="py">py (minimal Pi-style)</option>
              <option value="review">review (hard read-only)</option>
            </select>
            <span class="select-chevron" aria-hidden="true">
              <Icon name="chevron-down" size={14} />
            </span>
          </div>
        </div>
      </div>

      {#if errorText}
        <p class="dlg-error" role="alert">{errorText}</p>
      {/if}
    </div>

    <footer class="dlg-foot">
      <button type="button" class="ghost-btn" onclick={() => dialogEl?.close()}>Cancel</button>
      <button type="submit" class="primary-btn" disabled={submitting || !pathInput.trim()}>
        {submitting ? 'Adding…' : 'Add project'}
      </button>
    </footer>
  </form>
</dialog>

<style>
  @media (width > 34rem) {
    .add-project-dialog {
      margin: auto;
      padding: 0;
      inline-size: min(34rem, calc(100vw - 2rem));
      max-block-size: min(84dvh, 42rem, calc(var(--vv-height, 100dvh) - 1.5rem));
      border: 1px solid var(--border);
      border-radius: var(--r-xl);
      background: var(--surface-overlay);
      color: var(--text);
      box-shadow: var(--shadow-modal);
      overflow: hidden;
    }
  }

  .add-project-dialog[open] {
    display: flex;
    flex-direction: column;
  }

  .dlg-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    min-block-size: 3rem;
    padding: var(--sp-2) var(--sp-3) var(--sp-2) var(--sp-4);
    border-bottom: 1px solid var(--border-faint);
    flex-shrink: 0;
  }

  .dlg-title-wrap {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-2);
    color: var(--text);
  }

  .dlg-title-wrap h1 {
    margin: 0;
    font-size: var(--text-base);
    font-weight: 600;
  }

  .dlg-form {
    flex: 1;
    min-block-size: 0;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }

  .dlg-scroll {
    flex: 1;
    min-block-size: 0;
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    padding: var(--sp-4);
    overflow-y: auto;
    overscroll-behavior-y: contain;
  }

  .field-row {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
  }

  .field-label {
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--text-muted);
  }

  .path-bar {
    display: flex;
    gap: var(--sp-2);
  }

  .text-input {
    flex: 1;
    min-inline-size: 0;
    min-block-size: var(--h-control);
    block-size: var(--h-control);
    padding-inline: var(--sp-3);
    border-radius: var(--r-md);
    border: 1px solid var(--border-strong);
    background: var(--canvas);
    color: var(--text);
    font-size: var(--text-sm);
    outline: none;
    transition:
      border-color var(--dur-1) var(--ease-out),
      box-shadow var(--dur-1) var(--ease-out);
  }

  .text-input:focus {
    border-color: var(--ring);
    box-shadow: 0 0 0 3px var(--accent-surface);
  }

  .text-input.mono {
    font-family: var(--font-mono);
    font-size: var(--text-xs);
  }

  .select-wrap {
    position: relative;
    display: flex;
    align-items: center;
  }

  .select-input {
    appearance: none;
    -webkit-appearance: none;
    inline-size: 100%;
    min-inline-size: 0;
    min-block-size: var(--h-control);
    block-size: var(--h-control);
    padding-inline: var(--sp-3) 2.25rem;
    border-radius: var(--r-md);
    border: 1px solid var(--border-strong);
    background: var(--canvas);
    color: var(--text);
    font-size: var(--text-sm);
    cursor: pointer;
    outline: none;
    text-overflow: ellipsis;
    transition:
      border-color var(--dur-1) var(--ease-out),
      box-shadow var(--dur-1) var(--ease-out);
  }

  .select-input:focus {
    border-color: var(--ring);
    box-shadow: 0 0 0 3px var(--accent-surface);
  }

  .select-chevron {
    position: absolute;
    inset-inline-end: var(--sp-2h, 0.625rem);
    display: grid;
    place-items: center;
    color: var(--icon-muted);
    pointer-events: none;
  }

  .browser-box {
    flex: 0 0 auto;
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    background: var(--canvas);
    display: flex;
    flex-direction: column;
    max-block-size: clamp(10rem, 42dvh, 14rem);
    overflow: clip;
  }

  .browser-bar {
    flex-shrink: 0;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    padding: var(--sp-1h) var(--sp-2h, 0.625rem);
    border-bottom: 1px solid var(--border-faint);
    background: var(--surface-raised);
  }

  .browser-cwd {
    flex: 1;
    min-inline-size: 0;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text-muted);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .browser-bar .ghost-btn {
    flex-shrink: 0;
  }

  .browser-empty {
    margin: 0;
    padding: var(--sp-3);
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .dir-list {
    flex: 1 1 auto;
    min-block-size: 0;
    list-style: none;
    margin: 0;
    padding: var(--sp-1);
    overflow-y: auto;
    overscroll-behavior-y: contain;
    scrollbar-gutter: stable;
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
    min-block-size: max(2rem, var(--target-size));
    box-sizing: border-box;
    padding: var(--sp-1h) var(--sp-2h, 0.625rem);
    border-radius: var(--r-sm);
    font-size: var(--text-sm);
    color: var(--text);
    cursor: pointer;
    transition: background-color var(--dur-1) var(--ease-out);
  }

  @media (hover: hover) {
    .dir-item:hover {
      background: var(--wash-hover);
    }
  }

  .dir-item:active {
    background: var(--wash-press);
  }

  .dir-item:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
  }

  .dir-name {
    flex: 1;
    min-inline-size: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .git-tag {
    flex-shrink: 0;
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
    gap: var(--sp-2h, 0.625rem);
  }

  @media (max-width: 34rem) {
    .meta-grid {
      grid-template-columns: minmax(0, 1fr);
    }
  }

  .dlg-error {
    margin: 0;
    font-size: var(--text-xs);
    color: var(--err-text);
  }

  .dlg-foot {
    display: flex;
    justify-content: flex-end;
    gap: var(--sp-2);
    padding: var(--sp-3) var(--sp-4);
    border-top: 1px solid var(--border-faint);
    background: var(--surface-overlay);
    flex-shrink: 0;
  }

  .ghost-btn,
  .primary-btn {
    min-block-size: var(--h-control);
    block-size: var(--h-control);
    padding-inline: var(--sp-3);
    border-radius: var(--r-md);
    font-size: var(--text-sm);
    font-weight: 500;
    cursor: pointer;
    border: 1px solid var(--border);
    transition:
      background-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out),
      scale var(--dur-1) var(--ease-out);
  }

  .ghost-btn {
    background: transparent;
    color: var(--text-muted);
  }

  @media (hover: hover) {
    .ghost-btn:hover:not(:disabled) {
      background: var(--wash-hover);
      color: var(--text);
    }
  }

  .ghost-btn:active:not(:disabled) {
    background: var(--wash-press);
    color: var(--text);
  }

  .ghost-btn.xs {
    min-block-size: max(var(--h-control-sm), var(--target-size));
    block-size: auto;
    min-inline-size: var(--target-size);
    padding-inline: var(--sp-2);
    font-size: var(--text-xs);
  }

  .primary-btn {
    background: var(--accent);
    border-color: var(--accent);
    color: var(--accent-ink);
  }

  @media (hover: hover) {
    .primary-btn:hover:not(:disabled) {
      background: color-mix(in oklab, var(--accent) 88%, var(--ink));
    }
  }

  .primary-btn:active:not(:disabled) {
    scale: 0.98;
  }

  .primary-btn:disabled {
    opacity: 0.5;
    cursor: default;
  }

  /* Compact spacing when the virtual keyboard is open so the title/close header,
   * focused field, and sticky submit footer all remain visible and reachable. */
  :global(:root[data-keyboard-open='true']) .dlg-head,
  :global(:root[data-vv-pinned='true']) .dlg-head {
    min-block-size: 2.5rem;
    padding-block: var(--sp-1);
  }

  :global(:root[data-keyboard-open='true']) .dlg-scroll,
  :global(:root[data-vv-pinned='true']) .dlg-scroll {
    padding: var(--sp-2h) var(--sp-3);
    gap: var(--sp-2);
  }

  :global(:root[data-keyboard-open='true']) .browser-box,
  :global(:root[data-vv-pinned='true']) .browser-box {
    max-block-size: 8.5rem;
  }

  :global(:root[data-keyboard-open='true']) .dlg-foot,
  :global(:root[data-vv-pinned='true']) .dlg-foot {
    padding: var(--sp-2) var(--sp-3);
  }
</style>
