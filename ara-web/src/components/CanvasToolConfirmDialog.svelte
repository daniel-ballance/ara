<script lang="ts">
  import {
    COARSE_POINTER_MEDIA_QUERY,
    attachBackdropLightDismiss,
    captureOpener,
    isCoarsePointer,
    restoreOpener,
    watchMedia,
  } from '../lib/sheet';
  import type { PendingToolConfirmation } from '../lib/stores/canvasConfirmation.svelte';

  interface Props {
    pending: PendingToolConfirmation | null;
    onConfirm: () => void;
    onCancel: () => void;
  }

  let { pending, onConfirm, onCancel }: Props = $props();
  let dialogEl: HTMLDialogElement | undefined = $state();
  let coarsePointer = $state(isCoarsePointer());
  let openerEl: HTMLElement | null = null;

  $effect(() => watchMedia(COARSE_POINTER_MEDIA_QUERY, (matches) => {
    coarsePointer = matches;
  }));

  $effect(() => {
    if (!dialogEl) return;
    return attachBackdropLightDismiss(dialogEl);
  });

  $effect(() => {
    const el = dialogEl;
    if (!el) return;
    if (pending && !el.open) {
      openerEl = captureOpener();
      el.showModal();
    } else if (!pending && el.open) {
      el.close();
    }
  });

  function handleClose() {
    const el = dialogEl;
    const choice = el?.returnValue ?? '';
    if (el) el.returnValue = '';
    const opener = openerEl;
    openerEl = null;
    if (choice === 'confirm') {
      onConfirm();
    } else if (pending) {
      onCancel();
    }
    queueMicrotask(() => restoreOpener(opener, el));
  }

  const formattedArgs = $derived(
    pending ? JSON.stringify(pending.confirmation.args ?? {}, null, 2) : '{}',
  );
</script>

<dialog
  bind:this={dialogEl}
  class="modal-dialog mobile-sheet tool-confirm-dialog"
  {...{ closedby: 'any' } as Record<string, string>}
  aria-labelledby="tool-confirm-title"
  aria-describedby={pending?.confirmation.reason ? 'tool-confirm-reason tool-confirm-args' : 'tool-confirm-args'}
  onclose={handleClose}
>
  {#if pending}
    <!-- Coarse pointers focus a non-interactive anchor so showModal() never pops the keyboard. -->
    <!-- svelte-ignore a11y_autofocus -->
    <header
      class="tool-confirm-header"
      tabindex="-1"
      data-sheet-focus-root=""
      autofocus={coarsePointer ? true : undefined}
    >
      <span
        class="tool-confirm-badge"
        data-tone={pending.confirmation.destructive ? 'danger' : 'warning'}
      >
        {pending.confirmation.destructive
          ? 'Destructive MCP Tool'
          : pending.confirmation.trustedTemplate
            ? 'Confirm MCP Tool'
            : 'Model-Authored Binding'}
      </span>
      <h1 id="tool-confirm-title" class="tool-confirm-title">
        {pending.confirmation.title || pending.confirmation.tool}
      </h1>
    </header>

    <div class="tool-confirm-body">
      {#if pending.confirmation.reason}
        <p id="tool-confirm-reason" class="tool-confirm-reason">{pending.confirmation.reason}</p>
      {/if}

      <div class="tool-confirm-meta">
        <span class="tool-confirm-label">Tool</span>
        <code class="tool-confirm-code">
          {pending.confirmation.server}:{pending.confirmation.tool}
        </code>
      </div>

      <div class="tool-confirm-args">
        <span class="tool-confirm-label">Arguments</span>
        <pre id="tool-confirm-args" class="tool-confirm-pre">{formattedArgs}</pre>
      </div>
    </div>

    <form method="dialog" class="tool-confirm-actions">
      <!-- Safe action receives autofocus (fine pointers only) per destructive-dialog guidance -->
      <!-- svelte-ignore a11y_autofocus -->
      <button
        type="submit"
        value="cancel"
        class="tool-confirm-btn cancel"
        autofocus={coarsePointer ? undefined : true}
      >
        Cancel
      </button>
      <button
        type="submit"
        value="confirm"
        class="tool-confirm-btn confirm"
        data-destructive={pending.confirmation.destructive ? 'true' : undefined}
      >
        Run {pending.confirmation.tool}
      </button>
    </form>
  {/if}
</dialog>

<style>
  /* Base geometry, surface and bottom-sheet behavior come from `dialog.modal-dialog.mobile-sheet`
   * (@layer overlays + sheet.css); only the desktop width is narrowed here. */
  @media (width > 34rem) {
    .tool-confirm-dialog {
      inline-size: min(92vw, 29rem);
    }
  }

  .tool-confirm-header {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
    padding: var(--sp-4) var(--sp-5) 0;
  }

  .tool-confirm-body {
    display: flex;
    flex-direction: column;
    flex: 1 1 auto;
    gap: var(--sp-3);
    min-block-size: 0;
    padding: var(--sp-3) var(--sp-5);
    overflow-y: auto;
    overscroll-behavior: contain;
  }

  .tool-confirm-badge {
    align-self: flex-start;
    font-size: var(--text-2xs);
    font-weight: 600;
    letter-spacing: 0.03em;
    text-transform: uppercase;
    padding: 2px var(--sp-2);
    border-radius: var(--r-full);
    background: color-mix(in srgb, var(--warning) 18%, transparent);
    color: var(--warning);
  }

  .tool-confirm-badge[data-tone='danger'] {
    background: color-mix(in srgb, var(--err) 18%, transparent);
    color: var(--err);
  }

  .tool-confirm-title {
    margin: 0;
    font-size: var(--text-md);
    font-weight: 600;
    line-height: 1.3;
    overflow-wrap: anywhere;
  }

  .tool-confirm-reason {
    margin: 0;
    font-size: var(--text-sm);
    color: var(--text-muted);
    line-height: 1.45;
  }

  .tool-confirm-meta,
  .tool-confirm-args {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
    min-inline-size: 0;
  }

  .tool-confirm-label {
    font-size: var(--text-2xs);
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-muted);
  }

  .tool-confirm-code {
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    padding: var(--sp-1) var(--sp-2);
    border-radius: var(--r-sm);
    background: var(--code-bg);
    border: 1px solid var(--border);
    align-self: flex-start;
    max-inline-size: 100%;
    overflow-wrap: anywhere;
  }

  .tool-confirm-pre {
    margin: 0;
    padding: var(--sp-2) var(--sp-2h);
    border-radius: var(--r-md);
    background: var(--code-bg);
    border: 1px solid var(--border);
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    max-block-size: 11.25rem;
    overflow: auto;
    white-space: pre-wrap;
    word-break: break-word;
  }

  .tool-confirm-actions {
    display: flex;
    flex-wrap: wrap;
    flex-shrink: 0;
    justify-content: flex-end;
    gap: var(--sp-2);
    padding: var(--sp-1) var(--sp-5) var(--sp-4);
  }

  .tool-confirm-btn {
    min-block-size: var(--h-control);
    padding: 0 var(--sp-3h);
    border-radius: var(--r-md);
    font-size: var(--text-sm);
    font-weight: 500;
    cursor: pointer;
    border: 1px solid var(--border);
    background: transparent;
    color: var(--text);
    max-inline-size: 100%;
    overflow-wrap: anywhere;
  }

  .tool-confirm-btn.confirm {
    background: var(--accent);
    border-color: var(--accent);
    color: var(--accent-ink);
  }

  .tool-confirm-btn.confirm[data-destructive='true'] {
    background: var(--err);
    border-color: var(--err);
    color: var(--accent-ink);
  }

  @media (pointer: coarse) {
    .tool-confirm-btn {
      min-block-size: var(--target-size);
      flex: 1 1 auto;
    }
  }
</style>
