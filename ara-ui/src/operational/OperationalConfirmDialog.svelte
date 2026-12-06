<script lang="ts">
  import type { ToolConfirmationPayload } from '../protocol/canvas';

  interface Props {
    confirmation: ToolConfirmationPayload | null;
    onConfirm: () => void;
    onCancel: () => void;
  }

  let { confirmation, onConfirm, onCancel }: Props = $props();
  let dialogEl: HTMLDialogElement | undefined = $state();

  $effect(() => {
    const el = dialogEl;
    if (!el) return;
    if (confirmation && !el.open) {
      el.showModal();
    } else if (!confirmation && el.open) {
      el.close();
    }
  });

  function handleClose() {
    const el = dialogEl;
    const choice = el?.returnValue ?? '';
    if (el) el.returnValue = '';
    if (choice === 'confirm') {
      onConfirm();
    } else if (confirmation) {
      onCancel();
    }
  }

  const previewData = $derived.by(() => {
    const raw = confirmation?.preview;
    if (!raw || typeof raw !== 'object') return null;
    const summary = typeof raw.summary === 'string' ? raw.summary : null;
    const willPause = raw.will_pause === true;
    const rawTargets = Array.isArray(raw.targets)
      ? raw.targets
      : Array.isArray(raw.devices)
        ? raw.devices
        : [];
    const targets = rawTargets
      .filter((t): t is Record<string, unknown> => Boolean(t && typeof t === 'object'))
      .slice(0, 12)
      .map((t) => ({
        id: String(t.id ?? t.device_id ?? ''),
        name: String(t.name ?? t.label ?? t.id ?? ''),
        status: typeof t.current_status === 'string'
          ? t.current_status
          : typeof t.status === 'string'
            ? t.status
            : null,
      }));
    return { summary, willPause, targets, totalTargetCount: rawTargets.length };
  });

  const formattedArgs = $derived(
    confirmation ? JSON.stringify(confirmation.args ?? {}, null, 2) : '{}',
  );
</script>

<dialog
  bind:this={dialogEl}
  class="op-confirm-dialog"
  aria-labelledby="op-confirm-title"
  onclose={handleClose}
>
  {#if confirmation}
    <header class="op-confirm-header">
      <span class="op-confirm-badge" data-tone={confirmation.destructive ? 'danger' : 'warning'}>
        {confirmation.destructive ? 'Guarded Destructive Action' : 'Confirm Action'}
      </span>
      <h2 id="op-confirm-title" class="op-confirm-title">
        {confirmation.title || confirmation.tool}
      </h2>
    </header>

    <div class="op-confirm-body">
      {#if confirmation.reason}
        <p class="op-confirm-reason">{confirmation.reason}</p>
      {/if}

      <div class="op-confirm-meta">
        <span class="op-confirm-label">Tool</span>
        <code class="op-confirm-code">{confirmation.server}:{confirmation.tool}</code>
      </div>

      {#if previewData || confirmation.planDigest}
        <section class="op-confirm-preview" aria-label="Dry-run execution preview">
          <div class="op-confirm-preview-head">
            <span class="op-confirm-label">Dry-Run Preview</span>
            {#if previewData?.willPause}
              <span class="op-confirm-pill">Pauses for approval</span>
            {/if}
          </div>
          {#if previewData?.summary}
            <p class="op-confirm-summary">{previewData.summary}</p>
          {/if}
          {#if previewData && previewData.targets.length > 0}
            <ul class="op-confirm-targets">
              {#each previewData.targets as target (target.id || target.name)}
                <li>
                  <span class="op-confirm-target-id">{target.id || '—'}</span>
                  <span class="op-confirm-target-name">{target.name}</span>
                  {#if target.status}
                    <span class="op-confirm-target-status">{target.status}</span>
                  {/if}
                </li>
              {/each}
              {#if previewData.totalTargetCount > previewData.targets.length}
                <li class="op-confirm-target-more">
                  +{previewData.totalTargetCount - previewData.targets.length} more targets
                </li>
              {/if}
            </ul>
          {/if}
          {#if confirmation.planDigest}
            <div class="op-confirm-meta">
              <span class="op-confirm-label">Plan Digest</span>
              <code class="op-confirm-code">{confirmation.planDigest}</code>
            </div>
          {/if}
        </section>
      {/if}

      <div class="op-confirm-meta">
        <span class="op-confirm-label">Pinned Arguments</span>
        <pre class="op-confirm-pre">{formattedArgs}</pre>
      </div>
    </div>

    <form method="dialog" class="op-confirm-actions">
      <!-- svelte-ignore a11y_autofocus -->
      <button type="submit" value="cancel" class="op-confirm-btn" autofocus>Cancel</button>
      <button
        type="submit"
        value="confirm"
        class="op-confirm-btn confirm"
        data-destructive={confirmation.destructive ? 'true' : undefined}
      >
        Confirm & Run {confirmation.tool}
      </button>
    </form>
  {/if}
</dialog>

<style>
  .op-confirm-dialog {
    padding: 0;
    inline-size: min(92vw, 31rem);
    max-block-size: 86vh;
    border: 1px solid var(--border-strong);
    border-radius: var(--r-xl);
    background: var(--surface-overlay);
    color: var(--text);
    box-shadow: var(--shadow-modal);
  }

  .op-confirm-dialog:modal {
    overscroll-behavior: contain;
  }

  .op-confirm-dialog::backdrop {
    background: var(--backdrop);
    overflow: hidden;
    overscroll-behavior: contain;
  }

  .op-confirm-header {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
    padding: var(--sp-4) var(--sp-5) 0;
  }

  .op-confirm-badge {
    align-self: flex-start;
    font-size: var(--text-2xs);
    font-weight: 600;
    letter-spacing: 0.03em;
    text-transform: uppercase;
    padding: 2px var(--sp-2);
    border-radius: var(--r-full);
    background: var(--warning-surface);
    color: var(--warn);
  }

  .op-confirm-badge[data-tone='danger'] {
    background: var(--error-surface);
    color: var(--err);
  }

  .op-confirm-title {
    margin: 0;
    font-size: var(--text-md);
    font-weight: 600;
  }

  .op-confirm-body {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    padding: var(--sp-3) var(--sp-5);
    overflow-y: auto;
  }

  .op-confirm-reason,
  .op-confirm-summary {
    margin: 0;
    font-size: var(--text-sm);
    color: var(--text-muted);
    line-height: 1.45;
  }

  .op-confirm-summary {
    color: var(--text);
  }

  .op-confirm-meta {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
  }

  .op-confirm-label {
    font-size: var(--text-2xs);
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-muted);
  }

  .op-confirm-code {
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    padding: var(--sp-1) var(--sp-2);
    border-radius: var(--r-sm);
    background: var(--code-bg);
    border: 1px solid var(--border);
    overflow-wrap: anywhere;
  }

  .op-confirm-preview {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
    padding: var(--sp-2h) var(--sp-3);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--surface-raised);
  }

  .op-confirm-preview-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
  }

  .op-confirm-pill {
    font-size: var(--text-2xs);
    font-weight: 600;
    padding: 2px var(--sp-2);
    border-radius: var(--r-full);
    background: var(--accent-surface);
    color: var(--accent);
  }

  .op-confirm-targets {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
    max-block-size: 8rem;
    overflow-y: auto;
  }

  .op-confirm-targets li {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    font-size: var(--text-xs);
  }

  .op-confirm-target-id,
  .op-confirm-target-status {
    font-family: var(--font-mono);
    color: var(--text-muted);
  }

  .op-confirm-target-status {
    margin-inline-start: auto;
  }

  .op-confirm-target-name {
    font-weight: 500;
  }

  .op-confirm-target-more {
    color: var(--text-muted);
    font-style: italic;
  }

  .op-confirm-pre {
    margin: 0;
    padding: var(--sp-2);
    border-radius: var(--r-md);
    background: var(--code-bg);
    border: 1px solid var(--border);
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    max-block-size: 10rem;
    overflow: auto;
    white-space: pre-wrap;
  }

  .op-confirm-actions {
    display: flex;
    justify-content: flex-end;
    gap: var(--sp-2);
    padding: var(--sp-2) var(--sp-5) var(--sp-4);
  }

  .op-confirm-btn {
    min-block-size: var(--h-control);
    padding: 0 var(--sp-3h);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: transparent;
    color: var(--text);
    font: inherit;
    font-size: var(--text-sm);
    font-weight: 500;
    cursor: pointer;
  }

  .op-confirm-btn.confirm {
    background: var(--accent);
    border-color: var(--accent);
    color: var(--accent-ink);
  }

  .op-confirm-btn.confirm[data-destructive='true'] {
    background: var(--err);
    border-color: var(--err);
    color: var(--accent-ink);
  }
</style>
