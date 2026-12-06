<script lang="ts">
  import type { AuditEntryRecord } from '../lib/appStore.svelte';

  interface Props {
    entries: AuditEntryRecord[];
    onRefresh: () => void;
    onClose: () => void;
  }

  let { entries, onRefresh, onClose }: Props = $props();
  const ordered = $derived([...entries].reverse());
</script>

<aside class="audit-drawer" aria-label="Audit Ledger">
  <header class="audit-head">
    <h2 class="audit-title">Audit Ledger</h2>
    <div class="audit-actions">
      <button type="button" class="audit-btn" onclick={onRefresh}>Refresh</button>
      <button type="button" class="audit-btn" onclick={onClose} aria-label="Close Audit Ledger">
        Close
      </button>
    </div>
  </header>

  <ul class="audit-list" role="list">
    {#each ordered as item (`${item.seq}-${item.callId}`)}
      <li class="audit-row" data-phase={item.phase}>
        <div class="audit-row-top">
          <span class="audit-phase" data-phase={item.phase}>{item.phase}</span>
          <code class="audit-tool">{item.tool}</code>
          <span class="audit-seq">#{item.seq}</span>
        </div>
        <div class="audit-meta">
          <span>{item.scopeId}</span>
          {#if item.viewId}<span>{item.viewId}</span>{/if}
          {#if item.durationMs !== undefined}<span>{item.durationMs}ms</span>{/if}
        </div>
        {#if item.planDigest}
          <code class="audit-digest">{item.planDigest}</code>
        {/if}
        {#if item.error}
          <p class="audit-error">{item.error}</p>
        {:else if item.summary}
          <p class="audit-summary">{item.summary}</p>
        {/if}
      </li>
    {:else}
      <li class="audit-empty">No audited actions recorded yet.</li>
    {/each}
  </ul>
</aside>

<style>
  .audit-drawer {
    grid-area: copilot;
    display: flex;
    flex-direction: column;
    inline-size: 23rem;
    min-block-size: 0;
    border-inline-start: 1px solid var(--border-faint);
    background: var(--surface);
  }

  .audit-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: var(--sp-3);
    border-block-end: 1px solid var(--border-faint);
  }

  .audit-title {
    margin: 0;
    font-size: var(--text-sm);
    font-weight: 600;
  }

  .audit-actions {
    display: flex;
    gap: var(--sp-1h);
  }

  .audit-btn {
    padding: var(--sp-1) var(--sp-2);
    border-radius: var(--r-sm);
    border: 1px solid var(--border);
    background: transparent;
    color: var(--text-muted);
    font-size: var(--text-xs);
    cursor: pointer;
  }

  .audit-list {
    list-style: none;
    margin: 0;
    padding: var(--sp-2h);
    overflow-y: auto;
    scrollbar-gutter: stable;
    overscroll-behavior: contain;
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
  }

  .audit-row {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
    padding: var(--sp-2);
    border-radius: var(--r-md);
    border: 1px solid var(--border-faint);
    background: var(--surface-raised);
  }

  .audit-row-top {
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
  }

  .audit-phase {
    font-size: var(--text-2xs);
    font-weight: 600;
    text-transform: uppercase;
    padding: 1px var(--sp-1h);
    border-radius: var(--r-full);
    background: var(--surface);
    color: var(--text-muted);
  }

  .audit-phase[data-phase='completed'] {
    background: var(--success-surface);
    color: var(--ok);
  }

  .audit-phase[data-phase='blocked'],
  .audit-phase[data-phase='failed'] {
    background: var(--error-surface);
    color: var(--err);
  }

  .audit-phase[data-phase='intent'] {
    background: var(--accent-surface);
    color: var(--accent);
  }

  .audit-tool,
  .audit-digest {
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    overflow-wrap: anywhere;
  }

  .audit-seq {
    margin-inline-start: auto;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .audit-meta {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-1h);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .audit-summary,
  .audit-error {
    margin: 0;
    font-size: var(--text-2xs);
    line-height: 1.4;
  }

  .audit-error {
    color: var(--err);
  }

  .audit-empty {
    padding: var(--sp-4);
    text-align: center;
    font-size: var(--text-xs);
    color: var(--text-muted);
  }
</style>
