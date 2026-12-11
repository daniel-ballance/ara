<script lang="ts">
  import type { AraAppStore } from '../lib/appStore.svelte';

  interface Props {
    store: AraAppStore;
  }

  let { store }: Props = $props();
  const envId = $props.id();
  const modifier = typeof navigator !== 'undefined' && /Mac/.test(navigator.platform) ? '⌘' : 'Ctrl+';

  function handleEnvChange(e: Event) {
    const val = (e.currentTarget as HTMLSelectElement).value;
    if (val) void store.switchEnvironment(val);
  }
</script>

<header class="shell-header">
  <div class="header-left">
    <strong class="brand" title={`${store.activeRoute} · ${store.viewId}`}>Ara Console</strong>
    {#if store.workspace?.kind === 'module'}
      <code class="route-pill" data-testid="active-route">{store.activeRoute}</code>
    {/if}
    {#if store.reconnecting}
      <span class="reconn-pill" data-testid="reconnecting-badge">Reconnecting...</span>
    {/if}
  </div>

  <div class="header-controls">
    {#if store.status && store.status.environments.length > 0}
      <div class="env-picker">
        <label class="sr-only" for={envId}>Active environment</label>
        <select id={envId}
          class="env-select"
          data-testid="env-select"
          value={store.status.activeEnv}
          onchange={handleEnvChange}
        >
          {#each store.status.environments as env (env.name)}
            <option value={env.name}>{env.label}</option>
          {/each}
        </select>
      </div>
    {/if}

    {#if store.status}
      <span
        class="security-badge"
        data-mode={store.status.storageMode}
        data-testid="storage-mode"
        title={`Token storage backend: ${store.status.backend}`}
      >
        {store.status.storageMode === 'keychain' ? 'Keychain' : 'Session Memory'}
      </span>
    {/if}

    <div class="segmented" role="group" aria-label="Autonomy mode">
      <button
        type="button"
        class="seg-btn"
        aria-pressed={store.autonomyMode === 'observe'}
        data-testid="autonomy-observe"
        onclick={() => void store.setAutonomyMode('observe')}
      >
        Observe
      </button>
      <button
        type="button"
        class="seg-btn"
        aria-pressed={store.autonomyMode === 'assist'}
        disabled={store.autonomyCeiling === 'observe'}
        title={store.autonomyCeiling === 'observe' ? 'Locked to Observe by host autonomy ceiling' : undefined}
        data-testid="autonomy-assist"
        onclick={() => void store.setAutonomyMode('assist')}
      >
        Assist
      </button>
    </div>

    {#if store.workspace?.kind === 'module'}
    <div class="segmented" role="group" aria-label="Workspace layout">
      <button
        type="button"
        class="seg-btn"
        aria-pressed={store.layoutMode === 'dashboard'}
        data-testid="layout-dashboard"
        onclick={() => store.setLayoutMode('dashboard')}
      >
        Dashboard
      </button>
      <button
        type="button"
        class="seg-btn"
        aria-pressed={store.layoutMode === 'master-detail'}
        data-testid="layout-master-detail"
        onclick={() => store.setLayoutMode('master-detail')}
      >
        Master-Detail
      </button>
    </div>

    <button
      type="button"
      class="toolbar-btn"
      data-testid="tearout-trigger"
      onclick={() => void store.tearOutModule()}
    >
      Tear Out
    </button>
    {/if}

    <button
      type="button"
      class="toolbar-btn"
      data-testid="omnibar-trigger"
      onclick={() => (store.omnibarOpen = true)}
    >
      Commands <kbd>{modifier}K</kbd>
    </button>

    <button
      type="button"
      class="toolbar-btn"
      data-testid="audit-trigger"
      aria-pressed={store.auditOpen}
      onclick={() => store.toggleAudit()}
    >
      Audit
    </button>

    {#if store.workspace?.kind === 'module'}
    <button
      type="button"
      class="toolbar-btn"
      data-testid="copilot-trigger"
      aria-pressed={store.copilotOpen}
      onclick={() => store.toggleCopilot()}
    >
      Copilot
    </button>
    {/if}
  </div>
</header>

<style>
  .sr-only {
    position: absolute;
    inline-size: 1px;
    block-size: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }

  .shell-header {
    grid-area: header;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2h);
    padding: var(--sp-2) var(--sp-4);
    border-block-end: 1px solid var(--border-faint);
    background: var(--surface);
  }

  .header-left,
  .header-controls {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--sp-2);
  }

  .brand {
    font-size: var(--text-sm);
    letter-spacing: 0.01em;
  }

  @media (width < 82rem) { .route-pill { display: none; } }
  .route-pill {
    max-inline-size: 17rem;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    padding: 2px var(--sp-2);
    border-radius: var(--r-sm);
    background: var(--surface-raised);
    border: 1px solid var(--border-faint);
    color: var(--text-muted);
  }

  .reconn-pill {
    font-size: var(--text-2xs);
    font-weight: 600;
    padding: 2px var(--sp-2);
    border-radius: var(--r-full);
    background: var(--warning-surface);
    color: var(--warn);
  }

  .env-select {
    min-block-size: 26px;
    padding: 2px var(--sp-2);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--surface-raised);
    color: var(--text);
    font-size: var(--text-xs);
  }

  .security-badge {
    font-size: var(--text-2xs);
    font-weight: 600;
    padding: 2px var(--sp-2);
    border-radius: var(--r-full);
    background: var(--success-surface);
    color: var(--ok);
  }

  .security-badge[data-mode='session-memory'] {
    background: var(--warning-surface);
    color: var(--warn);
  }

  .segmented {
    display: inline-flex;
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    overflow: hidden;
  }

  .seg-btn {
    padding: var(--sp-1) var(--sp-2h);
    border: 0;
    background: transparent;
    color: var(--text-muted);
    font-size: var(--text-xs);
    cursor: pointer;
  }

  .seg-btn[aria-pressed='true'] {
    background: var(--accent-surface);
    color: var(--accent);
    font-weight: 600;
  }

  .toolbar-btn {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1h);
    padding: var(--sp-1) var(--sp-2h);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--surface-raised);
    color: var(--text);
    font-size: var(--text-xs);
    cursor: pointer;
  }

  .toolbar-btn:hover, .seg-btn[aria-pressed='false']:hover:enabled { background: var(--wash-hover); }
  .toolbar-btn[aria-pressed='true'] { background: var(--accent-surface); border-color: var(--accent-border); }
  .toolbar-btn kbd {
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }
</style>
