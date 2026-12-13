<script lang="ts">
  import { store, SCRATCH_PROJECT_ID } from '../lib/state.svelte';
  import { canTriage } from '../lib/threadLifecycle';
  import Icon from './Icon.svelte';
  import ThreadDialog from './ThreadDialog.svelte';

  let { focusComposer }: { focusComposer: () => void } = $props();
  const id = $props.id();
  const project = $derived(store.activeProjectId);
  const thread = $derived(store.threadId);
  const summary = $derived(store.sessionSummary(project, thread));
  const scratch = $derived(project === SCRATCH_PROJECT_ID);
  const busy = $derived(store.isRunning || !canTriage(store.getThreadStatus(project, thread)));
  const hasHistory = $derived(Boolean(store.items.length || summary?.message_count));
  let panel: HTMLDivElement;
  let action = $state<'rename' | 'delete' | null>(null);

  function startFresh() {
    store.newSession();
    focusComposer();
  }
</script>

{#if hasHistory}
  <button type="button" class="icon-btn mobile-only fresh" onclick={startFresh}
    aria-label={scratch ? 'New chat' : 'New thread in ' + store.workspaceName} title="Start fresh">
    <Icon name="square-pen" size={16} />
  </button>
{/if}
<button type="button" class="icon-btn" popovertarget={id} aria-label="Conversation actions" title="Conversation actions">
  <Icon name="ellipsis" size={17} />
</button>
<div class="actions" bind:this={panel} id={id} popover="auto">
  <button type="button" onclick={() => { panel.hidePopover(); startFresh(); }}>
    <Icon name="square-pen" size={15} />
    <span>{hasHistory ? 'Start fresh' : scratch ? 'New chat' : 'New thread'}
      <small>{hasHistory ? 'Keep this conversation in history' : 'In ' + store.workspaceName}</small>
    </span>
  </button>
  {#if summary || hasHistory}
    <button type="button" onclick={() => { panel.hidePopover(); action = 'rename'; }}>
      <Icon name="pencil" size={15} />Rename…
    </button>
    {#if summary}
      <button type="button" onclick={() => { panel.hidePopover(); void store.togglePinSession(thread, project); }}>
        <Icon name={summary.pinned ? 'pin-off' : 'pin'} size={15} />{summary.pinned ? 'Unpin' : 'Pin'}
      </button>
    {/if}
    {#if hasHistory}
      <button type="button" disabled={busy} onclick={() => { panel.hidePopover(); void store.forkActiveSession(); }}>
        <Icon name="git-fork" size={15} />Fork conversation
      </button>
      <button type="button" onclick={() => { panel.hidePopover(); void store.exportActiveThread('html'); }}>
        <Icon name="download" size={15} />Export as HTML
      </button>
    {/if}
    {#if summary}
      <button type="button" onclick={() => { panel.hidePopover(); void store.toggleArchiveSession(thread, project); }}>
        <Icon name="archive" size={15} />{summary.archived ? 'Restore from archive' : 'Archive'}
      </button>
    {/if}
    <button type="button" class="danger" disabled={busy} onclick={() => { panel.hidePopover(); action = 'delete'; }}>
      <Icon name="trash-2" size={15} />{busy ? 'Stop the turn to delete' : 'Delete…'}
    </button>
  {/if}
</div>
{#if action}
  <ThreadDialog title={store.activeSessionTitle || summary?.title || ''} {scratch} rename={action === 'rename'}
    onClose={() => action = null}
    onConfirm={(title) => action === 'rename'
      ? void store.renameSession(thread, title, project)
      : void store.removeSession(thread, project)} />
{/if}

<style>
  @container workspace (inline-size < 23rem) {
    .fresh { display: none; }
  }
  .actions {
    padding: var(--sp-1);
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    color: var(--text);
    background: var(--surface-overlay);
    box-shadow: var(--shadow-modal);
    max-inline-size: calc(100vw - 1rem);
    max-block-size: 80dvh;
    overflow: auto;
  }
  @supports (position-area: block-end) {
    .actions {
      margin: 4px 0 0;
      inset: auto;
      position-area: block-end span-inline-start;
      position-try-fallbacks: flip-block, flip-inline, flip-block flip-inline;
    }
  }
  .actions button {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    inline-size: 100%;
    padding: var(--sp-1h) var(--sp-3);
    min-block-size: max(2.125rem, var(--target-size));
    border: none;
    background: transparent;
    border-radius: var(--r-md);
    color: inherit;
    font-size: var(--text-sm);
    text-align: start;
    cursor: pointer;
  }
  .actions button:hover:not(:disabled) { background: var(--wash-hover); }
  .actions button:disabled { opacity: 0.6; cursor: default; }
  .actions .danger { color: var(--err-text); }
  small { display: block; margin-top: 2px; color: var(--text-muted); font-size: var(--text-xs); }
</style>
