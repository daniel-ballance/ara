<script lang="ts">
  import type { ThemeChoice } from '../lib/state.svelte';
  import type { PluginSummary } from '../lib/types';

  interface Props {
    open: boolean;
    authToken: string;
    authRequired: boolean;
    theme: ThemeChoice;
    permissionMode: string;
    plugins: PluginSummary[];
    onClose: () => void;
    onSaveToken: (token: string) => void;
    onThemeChange: (theme: ThemeChoice) => void;
    onReloadPlugins: () => void;
  }

  let {
    open,
    authToken,
    authRequired,
    theme,
    permissionMode,
    plugins,
    onClose,
    onSaveToken,
    onThemeChange,
    onReloadPlugins,
  }: Props = $props();

  let dialogEl: HTMLDialogElement | undefined = $state();
  let tokenDraft = $state('');

  $effect(() => {
    if (!dialogEl) return;
    if (open && !dialogEl.open) {
      tokenDraft = authToken;
      dialogEl.showModal();
    } else if (!open && dialogEl.open) {
      dialogEl.close();
    }
  });

  function handleClose() {
    if (dialogEl) dialogEl.returnValue = '';
    onClose();
  }

  function handleBackdropClick(event: MouseEvent) {
    if (event.target === dialogEl) {
      dialogEl?.close();
    }
  }

  function handleTokenSubmit(event: SubmitEvent) {
    event.preventDefault();
    onSaveToken(tokenDraft);
    dialogEl?.close();
  }
</script>

<dialog
  bind:this={dialogEl}
  class="modal-dialog"
  aria-labelledby="settings-dialog-title"
  onclose={handleClose}
  onclick={handleBackdropClick}
>
  <header class="dialog-header">
    <h1 id="settings-dialog-title">Connection &amp; Appearance</h1>
    <button type="button" class="btn btn-ghost" onclick={() => dialogEl?.close()} aria-label="Close">
      ✕
    </button>
  </header>

  <div class="dialog-body">
    <form class="section" onsubmit={handleTokenSubmit}>
      <label for="bearer-token-input" class="field-label">
        Server Bearer token {authRequired ? '(required by server)' : '(optional)'}
      </label>
      <div class="inline-row">
        <input
          id="bearer-token-input"
          type="password"
          class="field-input"
          bind:value={tokenDraft}
          autocomplete="off"
          placeholder="Paste ARA_SERVER_TOKEN…"
        />
        <button type="submit" class="btn btn-primary">Connect</button>
      </div>
      <p class="hint">Stored only in this tab's sessionStorage.</p>
    </form>

    <fieldset class="section theme-fieldset">
      <legend class="field-label">Appearance</legend>
      <div class="theme-options">
        {#each ['system', 'light', 'dark'] as const as mode}
          <label class="theme-pill" data-selected={theme === mode}>
            <input
              type="radio"
              name="ara-theme-mode"
              value={mode}
              checked={theme === mode}
              onchange={() => onThemeChange(mode)}
            />
            <span>{mode[0].toUpperCase() + mode.slice(1)}</span>
          </label>
        {/each}
      </div>
    </fieldset>

    <div class="section">
      <div class="meta-row">
        <span class="field-label">Permission mode</span>
        <span class="chip" data-tone="muted">{permissionMode}</span>
      </div>
      <div class="meta-row">
        <span class="field-label">Core plugins ({plugins.length})</span>
        <button type="button" class="btn" onclick={onReloadPlugins}>Reload plugins</button>
      </div>
      {#if plugins.length > 0}
        <ul class="plugin-list">
          {#each plugins as p}
            <li>
              <strong>{p.name}</strong>
              {#if p.commands && p.commands.length > 0}
                <span class="plugin-cmds">{p.commands.join(', ')}</span>
              {/if}
            </li>
          {/each}
        </ul>
      {/if}
    </div>
  </div>
</dialog>

<style>
  .dialog-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0.85rem 1rem;
    border-block-end: 1px solid var(--border);
  }

  .dialog-header h1 {
    font-size: 1.05rem;
    font-weight: 650;
  }

  .dialog-body {
    padding: 0.95rem 1rem 1.1rem;
    display: flex;
    flex-direction: column;
    gap: 1.1rem;
    overflow-y: auto;
  }

  .section {
    display: flex;
    flex-direction: column;
    gap: 0.4rem;
  }

  .field-label {
    font-size: 0.82rem;
    font-weight: 600;
    color: var(--fg-muted);
  }

  .field-input {
    flex: 1;
    padding: 0.45rem 0.65rem;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--bg);
  }

  .inline-row {
    display: flex;
    gap: 0.45rem;
  }

  .hint {
    margin: 0;
    font-size: 0.78rem;
    color: var(--fg-soft);
  }

  .theme-fieldset {
    border: 0;
    padding: 0;
    margin: 0;
  }

  .theme-options {
    display: flex;
    flex-wrap: wrap;
    gap: 0.45rem;
    margin-block-start: 0.2rem;
  }

  .theme-pill {
    padding: 0.35rem 0.75rem;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--bg);
    font-size: 0.86rem;
  }

  .theme-pill[data-selected='true'] {
    border-color: var(--accent);
    background: var(--accent-soft);
    color: var(--accent);
    font-weight: 600;
  }

  .meta-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem;
  }

  .plugin-list {
    list-style: none;
    margin: 0.25rem 0 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
    font-size: 0.84rem;
  }

  .plugin-list li {
    display: flex;
    justify-content: space-between;
    gap: 0.5rem;
    padding: 0.35rem 0.55rem;
    border-radius: var(--radius-sm);
    background: var(--bg-subtle);
  }

  .plugin-cmds {
    font-family: var(--font-mono);
    font-size: 0.78rem;
    color: var(--fg-muted);
  }
</style>
