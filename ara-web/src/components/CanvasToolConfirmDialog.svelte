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

  const previewData = $derived.by(() => {
    const raw = pending?.confirmation.preview;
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
    const totalTargetCount = rawTargets.length;
    return { summary, willPause, targets, totalTargetCount };
  });

  const planDigest = $derived(
    pending?.confirmation.planDigest && typeof pending.confirmation.planDigest === 'string'
      ? pending.confirmation.planDigest
      : null,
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

      {#if previewData || planDigest}
        <section class="tool-confirm-preview" aria-label="Dry-run execution preview">
          <div class="tool-confirm-preview-head">
            <span class="tool-confirm-label">Dry-Run Preview</span>
            {#if previewData?.willPause}
              <span class="tool-confirm-pill" data-tone="info">Pauses for approval</span>
            {/if}
          </div>
          {#if previewData?.summary}
            <p class="tool-confirm-summary">{previewData.summary}</p>
          {/if}
          {#if previewData && previewData.targets.length > 0}
            <ul class="tool-confirm-targets">
              {#each previewData.targets as target (target.id || target.name)}
                <li>
                  <span class="tool-confirm-target-id">{target.id || '—'}</span>
                  <span class="tool-confirm-target-name">{target.name}</span>
                  {#if target.status}
                    <span class="tool-confirm-target-status">{target.status}</span>
                  {/if}
                </li>
              {/each}
              {#if previewData.totalTargetCount > previewData.targets.length}
                <li class="tool-confirm-target-more">
                  +{previewData.totalTargetCount - previewData.targets.length} more targets
                </li>
              {/if}
            </ul>
          {/if}
          {#if planDigest}
            <div class="tool-confirm-digest">
              <span class="tool-confirm-label">Plan Digest</span>
              <code class="tool-confirm-code">{planDigest}</code>
            </div>
          {/if}
        </section>
      {/if}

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

  .tool-confirm-preview {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
    padding: var(--sp-2h) var(--sp-3);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--surface-raised);
  }

  .tool-confirm-preview-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    flex-wrap: wrap;
  }

  .tool-confirm-pill {
    font-size: var(--text-2xs);
    font-weight: 600;
    padding: 2px var(--sp-2);
    border-radius: var(--r-full);
    background: color-mix(in srgb, var(--accent) 16%, transparent);
    color: var(--accent);
  }

  .tool-confirm-summary {
    margin: 0;
    font-size: var(--text-sm);
    color: var(--text);
    line-height: 1.4;
  }

  .tool-confirm-targets {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
    max-block-size: 8rem;
    overflow-y: auto;
  }

  .tool-confirm-targets li {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    font-size: var(--text-xs);
    color: var(--text);
  }

  .tool-confirm-target-id {
    font-family: var(--font-mono);
    color: var(--text-muted);
  }

  .tool-confirm-target-name {
    font-weight: 500;
    overflow-wrap: anywhere;
  }

  .tool-confirm-target-status {
    margin-inline-start: auto;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .tool-confirm-target-more {
    color: var(--text-muted);
    font-style: italic;
  }

  .tool-confirm-digest {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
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
