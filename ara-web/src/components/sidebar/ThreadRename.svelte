<script lang="ts">
  import Icon from '../Icon.svelte';

  let { editingDraft = $bindable(), onCommit, onCancel }: {
    editingDraft: string;
    onCommit: () => void;
    onCancel: () => void;
  } = $props();

  /** Focus the rename field as soon as it mounts, while the tap that opened it still counts
   *  as a user gesture (iOS only raises the keyboard for gesture-driven focus). */
  function focusOnMount(node: HTMLInputElement) {
    node.focus();
    node.select();
  }
</script>

<form
  class="rename-form"
  onsubmit={(e) => {
    e.preventDefault();
    onCommit();
  }}
>
  <input
    type="text"
    class="rename-input"
    aria-label="Rename thread"
    enterkeyhint="done"
    bind:value={editingDraft}
    onkeydown={(e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        onCancel();
      }
    }}
    onblur={() => onCommit()}
    onfocus={(e) => {
      // iOS: wait for the keyboard, then keep the field above it.
      const el = e.currentTarget;
      setTimeout(() => el.isConnected && el.scrollIntoView({ block: 'center' }), 350);
    }}
    use:focusOnMount
  />
  <!-- Touch has no Escape key. preventDefault on pointerdown keeps focus in the
       input, so the blur handler does not save before Cancel runs. -->
  <button
    type="button"
    class="icon-btn rename-action"
    title="Cancel rename"
    aria-label="Cancel rename"
    onpointerdown={(e) => e.preventDefault()}
    onclick={onCancel}
  >
    <Icon name="x" size={14} />
  </button>
  <button
    type="submit"
    class="icon-btn rename-action"
    title="Save name"
    aria-label="Save name"
    onpointerdown={(e) => e.preventDefault()}
  >
    <Icon name="check" size={14} />
  </button>
</form>

<style>

  .rename-form {
    grid-column: 1 / -1;
    display: flex;
    align-items: center;
    gap: 2px;
  }
  .rename-action {
    display: none;
    flex-shrink: 0;
  }

  @media (hover: none), (pointer: coarse) {
    .rename-action {
      display: inline-grid;
      place-items: center;
      min-inline-size: 2rem;
      min-block-size: 2rem;
    }
  }

  .rename-input {
    flex: 1;
    min-inline-size: 0;
    inline-size: 100%;
    block-size: 1.65rem;
    padding-inline: var(--sp-1h);
    border-radius: var(--r-sm);
    border: 1px solid var(--ring);
    background: var(--surface);
    color: var(--text);
    font-size: var(--text-xs);
  }
</style>
