<script lang="ts">
  import type { AraAppStore } from '../lib/appStore.svelte';

  interface Props {
    store: AraAppStore;
  }

  let { store }: Props = $props();
  let showConnectForm = $state(false);
  let envNameDraft = $state('');
  let urlDraft = $state('');
  let tokenDraft = $state('');

  $effect(() => {
    if (store.status?.serverUrl && !urlDraft) {
      urlDraft = store.status.serverUrl;
    }
    if (store.status?.activeEnv && !envNameDraft) {
      envNameDraft = store.status.activeEnv;
    }
  });

  function submitConnection(e: SubmitEvent) {
    e.preventDefault();
    void store.connect(urlDraft, tokenDraft, false, envNameDraft.trim() || undefined);
    tokenDraft = '';
    showConnectForm = false;
  }
</script>

<nav class="shell-sidebar" aria-label="Live modules">
  <div class="sidebar-section">
    <div class="sidebar-heading-row">
      <h2 class="sidebar-heading">Modules</h2>
      <button type="button" class="link-btn" onclick={() => void store.refreshSurfaces()}>
        Refresh
      </button>
    </div>
    <ul class="module-list">
      {#each store.templates as tpl (tpl.name)}
        <li>
          <button
            type="button"
            class="module-item"
            data-active={store.activeModuleId === tpl.name ? 'true' : undefined}
            data-testid={`module-nav-${tpl.name}`}
            onclick={() => void store.openModule(tpl.name)}
          >
            <span class="module-title">{tpl.title || tpl.name}</span>
            <span class="module-slug">{tpl.name}</span>
          </button>
        </li>
      {:else}
        <li class="sidebar-empty">No saved modules found.</li>
      {/each}
    </ul>
  </div>

  <div class="sidebar-footer">
    <div class="conn-row">
      <span class="conn-dot" data-connected={store.connected ? 'true' : 'false'}></span>
      <span class="conn-url">{store.status?.serverUrl || 'Disconnected'}</span>
    </div>
    <button type="button" class="link-btn" onclick={() => (showConnectForm = !showConnectForm)}>
      {showConnectForm ? 'Hide Server' : 'Server & Environments'}
    </button>
    {#if showConnectForm}
      <form class="conn-form" onsubmit={submitConnection}>
        <label class="conn-field">
          <span>Environment Name</span>
          <input type="text" bind:value={envNameDraft} placeholder="local" required />
        </label>
        <label class="conn-field">
          <span>Server URL</span>
          <input type="url" bind:value={urlDraft} required />
        </label>
        <label class="conn-field">
          <span>Bearer Token (stored in main only)</span>
          <input type="password" bind:value={tokenDraft} placeholder="Leave blank to keep" />
        </label>
        <button type="submit" class="save-btn">Save & Connect</button>
      </form>
    {/if}
  </div>
</nav>

<style>
  .shell-sidebar {
    grid-area: sidebar;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    min-block-size: 0;
    border-inline-end: 1px solid var(--border-faint);
    background: var(--surface);
    padding: var(--sp-3);
    gap: var(--sp-3);
  }

  .sidebar-section {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
    min-block-size: 0;
    overflow-y: auto;
    scrollbar-gutter: stable;
    overscroll-behavior: contain;
  }

  .sidebar-heading-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }

  .sidebar-heading {
    margin: 0;
    font-size: var(--text-2xs);
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--text-muted);
  }

  .module-list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
  }

  .module-item {
    inline-size: 100%;
    display: flex;
    flex-direction: column;
    gap: 2px;
    padding: var(--sp-2);
    border-radius: var(--r-md);
    border: 1px solid transparent;
    background: transparent;
    text-align: start;
    cursor: pointer;
  }

  .module-item[data-active='true'] {
    background: var(--accent-surface);
    border-color: var(--accent-border);
  }

  .module-title {
    font-size: var(--text-sm);
    font-weight: 500;
  }

  .module-slug {
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .sidebar-empty {
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .sidebar-footer {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
    padding-block-start: var(--sp-2h);
    border-block-start: 1px solid var(--border-faint);
  }

  .conn-row {
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .conn-dot {
    inline-size: 8px;
    block-size: 8px;
    border-radius: var(--r-full);
    background: var(--err);
    flex-shrink: 0;
  }

  .conn-dot[data-connected='true'] {
    background: var(--ok);
  }

  .conn-url {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .conn-form {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
    padding-block-start: var(--sp-1);
  }

  .conn-field {
    display: flex;
    flex-direction: column;
    gap: 4px;
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .conn-field input {
    padding: var(--sp-1) var(--sp-2);
    border-radius: var(--r-sm);
    border: 1px solid var(--border);
    background: var(--bg);
    color: var(--text);
    font-size: var(--text-xs);
  }

  .save-btn {
    padding: var(--sp-1) var(--sp-2h);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--surface-raised);
    color: var(--text);
    font-size: var(--text-xs);
    cursor: pointer;
  }

  .link-btn {
    border: 0;
    background: transparent;
    color: var(--accent);
    font-size: var(--text-xs);
    cursor: pointer;
    padding: 0;
    align-self: flex-start;
  }
</style>
