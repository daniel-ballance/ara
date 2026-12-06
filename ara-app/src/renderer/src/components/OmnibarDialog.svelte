<script lang="ts">
  export interface OmnibarCommand {
    id: string;
    group: string;
    label: string;
    hint?: string;
    run: () => void;
  }

  interface Props {
    open: boolean;
    commands: OmnibarCommand[];
    onClose: () => void;
  }

  let { open, commands, onClose }: Props = $props();
  let dialogEl: HTMLDialogElement | undefined = $state();
  let inputEl: HTMLInputElement | undefined = $state();
  let query = $state('');
  let activeIndex = $state(0);
  let pressedOutside = false;

  const filtered = $derived.by(() => {
    const q = query.trim().toLowerCase();
    if (!q) return commands;
    return commands.filter(
      (cmd) =>
        cmd.label.toLowerCase().includes(q) ||
        cmd.group.toLowerCase().includes(q) ||
        (cmd.hint && cmd.hint.toLowerCase().includes(q)),
    );
  });

  $effect(() => {
    const el = dialogEl;
    if (!el) return;
    if (open && !el.open) {
      query = '';
      activeIndex = 0;
      el.showModal();
      queueMicrotask(() => inputEl?.focus());
    } else if (!open && el.open) {
      el.close();
    }
  });

  $effect(() => {
    if (activeIndex >= filtered.length) {
      activeIndex = Math.max(0, filtered.length - 1);
    }
  });

  function isOutsideDialog(e: PointerEvent, dialog: HTMLDialogElement): boolean {
    const r = dialog.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  }

  function handlePointerDown(e: PointerEvent) {
    if (!dialogEl || 'closedBy' in HTMLDialogElement.prototype) return;
    pressedOutside = isOutsideDialog(e, dialogEl);
  }

  function handlePointerUp(e: PointerEvent) {
    if (!dialogEl || 'closedBy' in HTMLDialogElement.prototype) return;
    if (pressedOutside && isOutsideDialog(e, dialogEl)) {
      dialogEl.close();
    }
    pressedOutside = false;
  }

  function handleClose() {
    if (dialogEl) dialogEl.returnValue = '';
    if (open) onClose();
  }

  function execute(cmd: OmnibarCommand) {
    onClose();
    cmd.run();
  }

  function handleKeydown(e: KeyboardEvent) {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (filtered.length > 0) activeIndex = (activeIndex + 1) % filtered.length;
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (filtered.length > 0) activeIndex = (activeIndex - 1 + filtered.length) % filtered.length;
    } else if (e.key === 'Enter') {
      const cmd = filtered[activeIndex];
      if (cmd) {
        e.preventDefault();
        execute(cmd);
      }
    }
  }
</script>

<dialog
  bind:this={dialogEl}
  class="omnibar-dialog"
  aria-labelledby="omnibar-title"
  {...({ closedby: 'any' } as Record<string, string>)}
  onclose={handleClose}
  onpointerdown={handlePointerDown}
  onpointerup={handlePointerUp}
>
  <div class="omnibar-shell">
    <div class="omnibar-head">
      <h1 id="omnibar-title" class="sr-only">Interact Omnibar</h1>
      <!-- svelte-ignore a11y_autofocus -->
      <input
        bind:this={inputEl}
        type="search"
        class="omnibar-input"
        placeholder="Jump to module, toggle layout, switch Observe/Assist..."
        aria-label="Filter commands"
        autofocus
        bind:value={query}
        onkeydown={handleKeydown}
      />
      <form method="dialog">
        <button type="submit" value="cancel" class="omnibar-close" aria-label="Close omnibar">
          Esc
        </button>
      </form>
    </div>

    <ul class="omnibar-list" role="listbox" aria-label="Available commands">
      {#each filtered as cmd, idx (cmd.id)}
        <li role="option" aria-selected={idx === activeIndex}>
          <button
            type="button"
            class="omnibar-item"
            data-active={idx === activeIndex ? 'true' : undefined}
            onmouseenter={() => (activeIndex = idx)}
            onclick={() => execute(cmd)}
          >
            <span class="omnibar-group">{cmd.group}</span>
            <span class="omnibar-label">{cmd.label}</span>
            {#if cmd.hint}
              <span class="omnibar-hint">{cmd.hint}</span>
            {/if}
          </button>
        </li>
      {:else}
        <li class="omnibar-empty">No matching commands.</li>
      {/each}
    </ul>
  </div>
</dialog>

<style>
  .sr-only {
    position: absolute;
    inline-size: 1px;
    block-size: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }

  .omnibar-dialog {
    padding: 0;
    margin-block-start: 12vh;
    inline-size: min(92vw, 38rem);
    max-block-size: 70vh;
    border: 1px solid var(--border-strong);
    border-radius: var(--r-xl);
    background: var(--surface-overlay);
    color: var(--text);
    box-shadow: var(--shadow-modal);
  }

  .omnibar-dialog:modal {
    overscroll-behavior: contain;
  }

  .omnibar-dialog::backdrop {
    background: var(--backdrop);
    overflow: hidden;
    overscroll-behavior: contain;
  }

  .omnibar-shell {
    display: flex;
    flex-direction: column;
    max-block-size: 70vh;
  }

  .omnibar-head {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    padding: var(--sp-3) var(--sp-3h);
    border-block-end: 1px solid var(--border-faint);
  }

  .omnibar-input {
    flex: 1 1 auto;
    min-inline-size: 0;
    border: 0;
    background: transparent;
    color: var(--text);
    font-size: var(--text-md);
    outline: none;
  }

  .omnibar-close {
    padding: var(--sp-1) var(--sp-2);
    border-radius: var(--r-sm);
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text-muted);
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    cursor: pointer;
  }

  .omnibar-list {
    list-style: none;
    margin: 0;
    padding: var(--sp-2);
    overflow-y: auto;
    scrollbar-gutter: stable;
    overscroll-behavior: contain;
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
  }

  .omnibar-item {
    inline-size: 100%;
    display: flex;
    align-items: center;
    gap: var(--sp-2h);
    padding: var(--sp-2) var(--sp-2h);
    border: 1px solid transparent;
    border-radius: var(--r-md);
    background: transparent;
    color: var(--text);
    text-align: start;
    cursor: pointer;
  }

  .omnibar-item[data-active='true'] {
    background: var(--accent-surface);
    border-color: var(--accent-border);
  }

  .omnibar-group {
    font-size: var(--text-2xs);
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-muted);
    min-inline-size: 4.5rem;
  }

  .omnibar-label {
    font-size: var(--text-sm);
    font-weight: 500;
  }

  .omnibar-hint {
    margin-inline-start: auto;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .omnibar-empty {
    padding: var(--sp-4);
    text-align: center;
    color: var(--text-muted);
    font-size: var(--text-sm);
  }
</style>
