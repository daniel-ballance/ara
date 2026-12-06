<script lang="ts">
  import type { PendingToolConfirmation } from '../lib/stores/canvasCoDrive';

  interface Props {
    pending: PendingToolConfirmation | null;
    onConfirm: () => void;
    onCancel: () => void;
  }

  let { pending, onConfirm, onCancel }: Props = $props();
  let dialogEl: HTMLDialogElement | undefined = $state();

  $effect(() => {
    const el = dialogEl;
    if (!el) return;
    if (pending && !el.open) {
      el.showModal();
    } else if (!pending && el.open) {
      el.close();
    }
  });

  function handleClose() {
    const el = dialogEl;
    const choice = el?.returnValue ?? '';
    if (el) el.returnValue = '';
    if (choice === 'confirm') {
      onConfirm();
    } else if (pending) {
      onCancel();
    }
  }

  const formattedArgs = $derived(
    pending ? JSON.stringify(pending.confirmation.args ?? {}, null, 2) : '{}',
  );
</script>

<dialog
  bind:this={dialogEl}
  class="tool-confirm-dialog"
  aria-labelledby="tool-confirm-title"
  onclose={handleClose}
>
  {#if pending}
    <div class="tool-confirm-body">
      <div class="tool-confirm-header">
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
      </div>

      {#if pending.confirmation.reason}
        <p class="tool-confirm-reason">{pending.confirmation.reason}</p>
      {/if}

      <div class="tool-confirm-meta">
        <span class="tool-confirm-label">Tool</span>
        <code class="tool-confirm-code">
          {pending.confirmation.server}:{pending.confirmation.tool}
        </code>
      </div>

      <div class="tool-confirm-args">
        <span class="tool-confirm-label">Arguments</span>
        <pre class="tool-confirm-pre">{formattedArgs}</pre>
      </div>

      <form method="dialog" class="tool-confirm-actions">
        <!-- Safe action receives autofocus per accessible destructive-dialog guidance -->
        <!-- svelte-ignore a11y_autofocus -->
        <button type="submit" value="cancel" class="tool-confirm-btn cancel" autofocus>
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
    </div>
  {/if}
</dialog>

<style>
  .tool-confirm-dialog {
    padding: 0;
    border: 1px solid var(--border);
    border-radius: var(--radius-lg, 12px);
    background: var(--bg-elevated, var(--surface));
    color: var(--text);
    max-width: min(460px, calc(100vw - 32px));
    width: 100%;
    box-shadow: 0 20px 50px rgb(0 0 0 / 0.45);
  }

  .tool-confirm-dialog:modal {
    overscroll-behavior: contain;
  }

  .tool-confirm-dialog::backdrop {
    background: rgb(0 0 0 / 0.55);
    overflow: hidden;
    overscroll-behavior: contain;
  }

  .tool-confirm-body {
    display: flex;
    flex-direction: column;
    gap: 12px;
    padding: 18px 20px;
  }

  .tool-confirm-header {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }

  .tool-confirm-badge {
    align-self: flex-start;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.03em;
    text-transform: uppercase;
    padding: 2px 8px;
    border-radius: 999px;
    background: color-mix(in srgb, var(--warning, #d97706) 18%, transparent);
    color: var(--warning, #d97706);
  }

  .tool-confirm-badge[data-tone='danger'] {
    background: color-mix(in srgb, var(--error, #ef4444) 18%, transparent);
    color: var(--error, #ef4444);
  }

  .tool-confirm-title {
    margin: 0;
    font-size: 16px;
    font-weight: 600;
    line-height: 1.3;
  }

  .tool-confirm-reason {
    margin: 0;
    font-size: 13px;
    color: var(--text-muted);
    line-height: 1.45;
  }

  .tool-confirm-meta,
  .tool-confirm-args {
    display: flex;
    flex-direction: column;
    gap: 4px;
  }

  .tool-confirm-label {
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-muted);
  }

  .tool-confirm-code {
    font-family: var(--font-mono);
    font-size: 12px;
    padding: 4px 8px;
    border-radius: 6px;
    background: var(--bg-subtle, rgb(255 255 255 / 0.04));
    border: 1px solid var(--border);
    align-self: flex-start;
  }

  .tool-confirm-pre {
    margin: 0;
    padding: 8px 10px;
    border-radius: 8px;
    background: var(--bg-subtle, rgb(255 255 255 / 0.04));
    border: 1px solid var(--border);
    font-family: var(--font-mono);
    font-size: 12px;
    max-height: 180px;
    overflow: auto;
    white-space: pre-wrap;
    word-break: break-word;
  }

  .tool-confirm-actions {
    display: flex;
    justify-content: flex-end;
    gap: 8px;
    margin-top: 4px;
  }

  .tool-confirm-btn {
    padding: 7px 14px;
    border-radius: 8px;
    font-size: 13px;
    font-weight: 500;
    cursor: pointer;
    border: 1px solid var(--border);
    background: transparent;
    color: var(--text);
  }

  .tool-confirm-btn.confirm {
    background: var(--accent);
    border-color: var(--accent);
    color: var(--accent-fg, #fff);
  }

  .tool-confirm-btn.confirm[data-destructive='true'] {
    background: var(--error, #dc2626);
    border-color: var(--error, #dc2626);
    color: #fff;
  }
</style>
