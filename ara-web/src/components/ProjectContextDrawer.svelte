<script lang="ts">
  import {
    deleteContextUpload, fetchContextFileBlob, fetchContextFileText,
    InstructionsConflict, patchContextInstructions, uploadContextFile,
    type AGUIRequestOptions,
  } from '../lib/agui';
  import { safeMarkdown } from '../lib/markdown';
  import { captureOpener, restoreOpener, watchMedia } from '../lib/sheet';
  import { attachBackdropLightDismiss } from '../lib/timeline';
  import type { ContextFileEntry, ContextSnapshot } from '../lib/types';
  import Icon from './Icon.svelte';

  interface Props {
    opts: AGUIRequestOptions;
    threadId?: string;
    snapshot: ContextSnapshot | null;
    loading: boolean;
    loadError: string | null;
    onRefresh: () => Promise<void>;
    onClose: () => void;
  }

  let { opts, threadId, snapshot, loading, loadError, onRefresh, onClose }: Props = $props();
  let modal = $state(false);
  let dialog: HTMLDialogElement | undefined = $state();
  let aside: HTMLElement | undefined = $state();
  let draft = $state('');
  let original = $state('');
  let revision = $state('empty');
  let dirty = $state(false);
  let saving = $state(false);
  let uploading = $state(false);
  let conflict = $state<InstructionsConflict | null>(null);
  let error = $state<string | null>(null);
  let preview = $state<{ file: ContextFileEntry; text?: string; url?: string } | null>(null);
  let previewRequest = 0;
  const opener = captureOpener();

  $effect(() => watchMedia('(max-width: 72rem)', (matches) => { modal = matches; }));
  $effect(() => {
    if (!dialog) return;
    dialog.showModal();
    return attachBackdropLightDismiss(dialog);
  });
  $effect(() => {
    if (aside) aside.querySelector('button')?.focus({ preventScroll: true });
  });
  $effect(() => () => {
    previewRequest++;
    restoreOpener(opener);
  });
  $effect(() => {
    const url = preview?.url;
    return () => { if (url) URL.revokeObjectURL(url); };
  });
  $effect(() => {
    if (snapshot && !dirty && !conflict) {
      draft = original = snapshot.instructions;
      revision = snapshot.instructionsRevision;
    }
  });

  async function save(expected = revision) {
    if (saving || !snapshot) return;
    saving = true;
    error = null;
    try {
      const result = await patchContextInstructions(opts, draft, expected, threadId);
      original = result.content;
      revision = result.revision;
      conflict = null;
      await onRefresh();
      dirty = draft !== original;
    } catch (err) {
      if (err instanceof InstructionsConflict) conflict = err;
      else error = err instanceof Error ? err.message : String(err);
    } finally {
      saving = false;
    }
  }

  async function refreshAfter(operation: () => Promise<unknown>) {
    error = null;
    try {
      await operation();
      await onRefresh();
    } catch (err) {
      error = err instanceof Error ? err.message : String(err);
    }
  }

  async function upload(files: FileList | File[]) {
    if (uploading || !files.length) return;
    uploading = true;
    try {
      for (const file of files) {
        await refreshAfter(() => uploadContextFile(opts, file, threadId));
      }
    } finally {
      uploading = false;
    }
  }

  async function openPreview(group: 'uploads' | 'artifacts', file: ContextFileEntry) {
    const request = ++previewRequest;
    preview = { file };
    error = null;
    try {
      if (file.previewKind === 'image') {
        const blob = await fetchContextFileBlob(opts, group, file.name, threadId);
        if (request === previewRequest) preview = { file, url: URL.createObjectURL(blob) };
      } else if (file.previewKind !== 'download') {
        const text = await fetchContextFileText(opts, group, file.name, threadId);
        if (request === previewRequest) preview = { file, text };
      }
    } catch (err) {
      if (request === previewRequest) error = err instanceof Error ? err.message : String(err);
    }
  }

  async function download(group: 'uploads' | 'artifacts', file: ContextFileEntry) {
    try {
      const blob = await fetchContextFileBlob(opts, group, file.name, threadId);
      const url = URL.createObjectURL(blob.slice(0, blob.size, 'application/octet-stream'));
      const link = document.createElement('a');
      link.href = url;
      link.download = file.name.split('/').at(-1) ?? file.name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) {
      error = err instanceof Error ? err.message : String(err);
    }
  }

  function handleKeys(event: KeyboardEvent) {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 's') {
      event.preventDefault();
      event.stopPropagation();
      if (dirty && !conflict) void save();
    } else if (event.key === 'Escape' && !modal) {
      event.preventDefault();
      event.stopPropagation();
      onClose();
    }
  }
</script>

{#snippet content()}
  <div class="context-heading">
    <h2>Context</h2>
    <button type="button" aria-label="Close context" onclick={onClose}><Icon name="x" size={17} /></button>
  </div>
  <div class="context-content" aria-busy={loading}>
    {#if error || loadError}
      <p role="alert">{error ?? loadError}</p>
    {/if}
    {#if !snapshot && loading}<p role="status">Loading context…</p>{/if}

    <section aria-label="Agent Instructions">
      <label for="context-instructions">Agent Instructions</label>
      <textarea id="context-instructions" rows="6" bind:value={draft}
        disabled={!snapshot || saving}
        oninput={(event) => { dirty = event.currentTarget.value !== original; }}></textarea>
      {#if conflict}
        <p role="alert">Instructions changed since you opened them.</p>
        <div class="actions">
          <button type="button" onclick={() => {
            if (!conflict) return;
            draft = original = conflict.content;
            revision = conflict.currentRevision;
            dirty = false;
            conflict = null;
            void onRefresh();
          }}>Reload</button>
          <button type="button" disabled={saving} onclick={() => void save(conflict?.currentRevision)}>Overwrite</button>
        </div>
      {:else}
        <button type="button" disabled={!dirty || saving} onclick={() => void save()}>
          {saving ? 'Saving…' : 'Save instructions'}
        </button>
      {/if}
    </section>

    <section aria-label="Uploads">
      <h3>Uploads</h3>
      <label class="dropzone"
        ondragover={(event) => event.preventDefault()}
        ondrop={(event) => {
          event.preventDefault();
          event.stopPropagation();
          if (event.dataTransfer) void upload(event.dataTransfer.files);
        }}>
        <span>{uploading ? 'Uploading…' : 'Drop files or choose files'}</span>
        <input type="file" multiple disabled={uploading} onchange={(event) => {
          const input = event.currentTarget;
          if (input.files) void upload(Array.from(input.files));
          input.value = '';
        }} />
      </label>
      {@render fileList('uploads', snapshot?.uploads ?? [])}
    </section>

    <section aria-label="Artifacts">
      <h3>Artifacts</h3>
      {@render fileList('artifacts', snapshot?.artifacts ?? [])}
    </section>

    {#if preview}
      <section aria-label="File preview">
        <div class="context-heading">
          <h3>{preview.file.name}</h3>
          <button type="button" aria-label="Close preview" onclick={() => { previewRequest++; preview = null; }}>
            <Icon name="x" size={15} />
          </button>
        </div>
        {#if preview.url}
          <img src={preview.url} alt={preview.file.name} />
        {:else if preview.text !== undefined}
          {#if preview.file.previewKind === 'markdown'}
            <div class="markdown" use:safeMarkdown={preview.text}></div>
          {:else}
            <pre><code>{preview.text}</code></pre>
          {/if}
          {#if preview.file.sizeBytes > 512 * 1024}<p>Showing the first 512 KiB.</p>{/if}
        {:else if preview.file.previewKind === 'download'}
          <p>Download this file to view it.</p>
        {/if}
      </section>
    {/if}
  </div>
{/snippet}

{#snippet fileList(group: 'uploads' | 'artifacts', files: ContextFileEntry[])}
  {#if files.length}
    <ul>
      {#each files as file (file.name)}
        <li>
          <span>{file.name}</span>
          <div class="actions">
            <button type="button" aria-label={`Preview ${file.name}`} onclick={() => void openPreview(group, file)}>Preview</button>
            <button type="button" aria-label={`Download ${file.name}`} onclick={() => void download(group, file)}>Download</button>
            {#if group === 'uploads'}
              <button type="button" aria-label={`Remove ${file.name}`}
                onclick={() => void refreshAfter(() => deleteContextUpload(opts, file.name, threadId))}>Remove</button>
            {/if}
          </div>
        </li>
      {/each}
    </ul>
  {:else}
    <p>No {group} yet.</p>
  {/if}
{/snippet}

{#if modal}
  <dialog bind:this={dialog} class="context-dialog mobile-sheet" aria-label="Project context"
    {...{ closedby: 'any' } as Record<string, string>}
    onclose={onClose} onkeydown={handleKeys}>
    {@render content()}
  </dialog>
{:else}
  <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
  <aside bind:this={aside} class="context-drawer" aria-label="Project context" tabindex="-1" onkeydown={handleKeys}>
    {@render content()}
  </aside>
{/if}

<style>
  .context-drawer, .context-dialog {
    color: var(--text);
    background: var(--surface-overlay);
  }
  .context-drawer, .context-dialog[open] {
    display: flex;
    flex-direction: column;
    min-block-size: 0;
    overflow: hidden;
  }
  .context-drawer {
    flex: 0 0 22rem;
    border-inline-start: 1px solid var(--border);
  }
  @media (34rem < width <= 72rem) {
    .context-dialog {
      margin: 0 0 0 auto;
      block-size: 100dvh;
      max-block-size: 100dvh;
      inline-size: min(24rem, 90vw);
      border: 1px solid var(--border);
      padding: 0;
    }
  }
  .context-heading, .actions {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--sp-2);
  }
  .context-heading {
    justify-content: space-between;
    padding: var(--sp-2) var(--sp-3);
    border-block-end: 1px solid var(--border-faint);
  }
  h2, h3, p { margin: 0; }
  h2 { font-size: var(--text-base); }
  h3, label, p { font-size: var(--text-sm); }
  .context-content {
    min-block-size: 0;
    overflow: auto;
    overscroll-behavior: contain;
    padding: var(--sp-3);
    padding-block-end: max(var(--sp-3), env(safe-area-inset-bottom));
  }
  section { display: grid; gap: var(--sp-2); margin-block-end: var(--sp-4); min-inline-size: 0; }
  textarea, button, .dropzone {
    color: inherit;
    background: var(--canvas);
    border: 1px solid var(--border-strong);
    border-radius: var(--r-md);
    padding: var(--sp-2);
  }
  textarea { inline-size: 100%; resize: vertical; box-sizing: border-box; }
  button {
    min-block-size: max(var(--target-size), 2rem);
    min-inline-size: max(var(--target-size), 2rem);
    cursor: pointer;
  }
  button:disabled { opacity: 0.55; cursor: default; }
  .dropzone { display: grid; gap: var(--sp-2); border-style: dashed; }
  input[type="file"] { min-block-size: var(--target-size); max-inline-size: 100%; }
  ul { margin: 0; padding: 0; list-style: none; }
  li { padding-block: var(--sp-2); border-block-end: 1px solid var(--border-faint); }
  li > span, h3 { overflow-wrap: anywhere; }
  pre { white-space: pre-wrap; overflow-wrap: anywhere; margin: 0; }
  img { max-inline-size: 100%; max-block-size: 25rem; object-fit: contain; }
</style>
