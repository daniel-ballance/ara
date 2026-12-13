<script lang="ts">
  import { onMount, tick } from 'svelte';
  import { attachBackdropLightDismiss } from '../lib/sheet';

  let { title, scratch, onConfirm, onClose, rename = false }: {
    title: string;
    scratch: boolean;
    rename?: boolean;
    onConfirm: (title: string) => void;
    onClose: () => void;
  } = $props();

  const id = $props.id();
  let dialog: HTMLDialogElement;
  let field: HTMLInputElement | undefined = $state();
  let name = $state('');
  const noun = $derived(scratch ? 'chat' : 'thread');
  onMount(() => {
    name = title;
    dialog.showModal();
    void tick().then(() => field?.select());
    return attachBackdropLightDismiss(dialog);
  });

  function submit(event: SubmitEvent) {
    event.preventDefault();
    if (rename && !name.trim()) return;
    dialog.close();
    onConfirm(name.trim());
  }
</script>

<dialog bind:this={dialog} class="modal-dialog" aria-labelledby={id} closedby="any" onclose={onClose}>
  <form onsubmit={submit}>
    <h2 id={id}>{rename ? 'Rename ' + noun : 'Delete ' + noun + '?'}</h2>
    {#if rename}
      <input class="field-input" aria-label="New title" bind:this={field} bind:value={name} />
    {:else}
      <p>“{title || (scratch ? 'New chat' : 'New thread')}”</p>
      <p>{scratch
        ? 'This permanently deletes the conversation and its workspace files, including uploads.'
        : 'This permanently deletes the conversation. Project files stay on disk.'}
        Archive instead if you might need it later.</p>
    {/if}
    <footer>
      <button type="button" class="btn btn-ghost" onclick={() => dialog.close()}>Cancel</button>
      <button type="submit" class="btn" class:btn-danger={!rename} class:btn-primary={rename}
        disabled={rename && !name.trim()}>{rename ? 'Save name' : 'Delete permanently'}</button>
    </footer>
  </form>
</dialog>

<style>
  dialog.modal-dialog { inline-size: min(92vw, 26rem); }
  form { padding: var(--sp-4); overflow: auto; display: grid; gap: var(--sp-3); }
  h2 { margin: 0; font-size: var(--text-md); }
  p { margin: 0; font-size: var(--text-sm); overflow-wrap: anywhere; }
  p + p { color: var(--text-muted); }
  footer { display: flex; justify-content: flex-end; gap: var(--sp-2); flex-wrap: wrap; }
  input { min-inline-size: 0; inline-size: 100%; }
</style>
