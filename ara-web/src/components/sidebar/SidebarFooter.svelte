<script lang="ts">
  import Icon from '../Icon.svelte';

  let { undo, hubEnabled, authRequired, onUndo, onAddProject, onOpenSettings, onOpenBots }: {
    undo: { id: number; label: string } | null;
    hubEnabled: boolean;
    authRequired: boolean;
    onUndo: () => void;
    onAddProject: () => void;
    onOpenSettings: () => void;
    onOpenBots?: () => void;
  } = $props();
</script>

<div class="sidebar-footer">
  {#if undo}
    <div class="undo-notice" role="status">
      <span>{undo.label}</span>
      <button type="button" class="undo-btn" onclick={onUndo}>Undo</button>
    </div>
  {/if}
  <div class="footer-actions" data-auth-required={authRequired || undefined}>
    {#if hubEnabled}
      <button type="button" class="footer-row" onclick={onAddProject}>
        <Icon name="folder-plus" size={16} />
        <span>Add project</span>
      </button>
      {#if onOpenBots}
        <button type="button" class="footer-row" onclick={onOpenBots}>
          <Icon name="sparkles" size={16} />
          <span>Bots</span>
        </button>
      {/if}
    {/if}
    <button
      type="button"
      class="footer-row"
      data-attention={authRequired}
      onclick={onOpenSettings}
    >
      <Icon name={authRequired ? 'key-round' : 'settings'} size={16} />
      <span>{authRequired ? 'Sign in with token' : 'Settings'}</span>
    </button>
  </div>
</div>

<style>
  .undo-notice {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    min-block-size: var(--h-control-sm);
    padding-inline: var(--sp-2);
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  @starting-style {
    .undo-notice {
      opacity: 0;
    }
  }

  .undo-notice {
    transition: opacity var(--dur-2) var(--ease-out);
  }

  .undo-btn {
    all: unset;
    display: inline-flex;
    align-items: center;
    min-block-size: var(--target-size);
    padding-inline: var(--sp-2);
    border-radius: var(--r-sm);
    font-weight: 600;
    color: var(--accent-text);
    cursor: pointer;
  }

  @media (hover: hover) {
    .undo-btn:hover {
      background: var(--wash-hover);
    }
  }

  .undo-btn:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
  }

  .sidebar-footer {
    border-top: 1px solid var(--border-faint);
    padding: var(--sp-1) var(--sp-2);
    display: flex;
    flex-direction: column;
    gap: 2px;
    flex-shrink: 0;
  }

  .footer-actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-1);
  }

  .footer-actions[data-auth-required='true'] {
    flex-direction: column;
    align-items: stretch;
  }

  .footer-row {
    all: unset;
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    flex: 1 0 auto;
    justify-content: center;
    min-block-size: max(1.85rem, var(--target-size));
    padding-inline: var(--sp-1);
    border-radius: var(--r-md);
    font-size: var(--text-xs);
    color: var(--text-muted);
    white-space: nowrap;
    cursor: pointer;
    box-sizing: border-box;
    transition:
      background-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  .footer-actions:not([data-auth-required]) .footer-row:not(:only-child) {
    flex-direction: column;
    gap: var(--sp-1);
    padding-block: var(--sp-2);
    min-inline-size: max-content;
  }

  @media (hover: hover) {
    .footer-row:hover {
      background: var(--wash-hover);
      color: var(--text);
    }
  }

  .footer-row:active {
    background: var(--wash-press);
    color: var(--text);
  }

  .footer-row:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
  }

  .footer-row[data-attention='true'] {
    color: var(--accent-text);
  }
</style>
