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
  let input: HTMLTextAreaElement;

  let ready = false;
  $effect(() => {
    if (!disabled && !ready && !document.querySelector('dialog[open]')) {
      ready = true;
      input.focus({ preventScroll: true });
    }
  });

  function send() {
    const text = draft.trim();
    if (!text || streaming || disabled) return;
    draft = '';
    input.focus();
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
  <label for={id}>{label}</label>
  <textarea {id} bind:this={input} bind:value={draft} rows="2" {disabled} onkeydown={keydown}
    placeholder="Ask Ara…" enterkeyhint="send"></textarea>
  <div class="actions">
    <span>Enter to send · Shift+Enter for a new line</span>
    {#if streaming}
      <button type="button" aria-label="Stop" title="Stop" onclick={onStop}>
        <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><rect x="1" y="1" width="12" height="12" rx="2" fill="currentColor"/></svg>
      </button>
    {:else}
      <button type="submit" aria-label="Send" title="Send (Enter)" disabled={disabled || !draft.trim()}>
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M12 19V5m-6 6 6-6 6 6"/>
        </svg>
      </button>
    {/if}
  </div>
</form>

<style>
  label { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  form {
    inline-size: min(calc(100% - 2 * var(--sp-3)), var(--content-max));
    margin: var(--sp-1) auto var(--sp-3);
    background: var(--surface-raised);
    border: 1px solid var(--border);
    border-radius: var(--r-2xl);
    padding: var(--sp-3) var(--sp-2) var(--sp-2) var(--sp-4);
    box-shadow: var(--shadow-float);
  }
  form:focus-within { border-color: var(--ring); box-shadow: var(--shadow-float), 0 0 0 3px var(--accent-surface); }
  form textarea {
    display: block;
    inline-size: 100%;
    field-sizing: content;
    min-block-size: 2lh;
    max-block-size: min(10lh, 26vh);
    background: transparent;
    border: 0;
    padding: 0;
    outline: none;
    resize: none;
    font: var(--text-md)/1.5 var(--font-sans);
  }
  .actions { display: flex; align-items: center; gap: var(--sp-2); margin-block-start: var(--sp-1h); font-size: var(--text-2xs); color: var(--text-faint); }
  button { margin-inline-start: auto; flex: none; display: grid; place-items: center; inline-size: 2rem; block-size: 2rem; background: var(--accent); color: var(--accent-ink); border: none; border-radius: 50%; cursor: pointer; }
  button[type='button'] { background: var(--ink); color: var(--canvas); }
  button:disabled { cursor: default; color: var(--text-faint); background: var(--wash-press); }
  button:hover:enabled { filter: brightness(1.15); }
</style>
