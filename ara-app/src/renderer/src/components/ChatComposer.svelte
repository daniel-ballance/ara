<script lang="ts">
  let { onSend, onStop, streaming, disabled = false, label = 'Message' }: {
    onSend: (text: string) => void;
    onStop: () => void;
    streaming: boolean;
    disabled?: boolean;
    label?: string;
  } = $props();
  const id = $props.id();
  let draft = $state('');

  function send() {
    const text = draft.trim();
    if (!text || streaming || disabled) return;
    draft = '';
    onSend(text);
  }

  function keydown(event: KeyboardEvent) {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      send();
    }
  }
</script>

<form onsubmit={(event) => { event.preventDefault(); send(); }}>
  <div class="field">
    <label for={id}>{label}</label>
    <textarea {id} bind:value={draft} rows="2" {disabled} onkeydown={keydown} placeholder="Ask Ara…" enterkeyhint="send"></textarea>
  </div>
  {#if streaming}
    <button type="button" class="console-button" onclick={onStop}>Stop</button>
  {:else}
    <button type="submit" class="console-button primary" disabled={disabled || !draft.trim()}>Send</button>
  {/if}
</form>

<style>
  form { display: flex; align-items: end; gap: var(--sp-2); padding: var(--sp-3); border-block-start: 1px solid var(--border-faint); }
  .field { flex: 1; min-inline-size: 0; }
  label { display: block; font-size: var(--text-xs); color: var(--text-muted); margin-block-end: var(--sp-1); }
  textarea { inline-size: 100%; resize: vertical; max-block-size: 9rem; display: block; }
</style>
