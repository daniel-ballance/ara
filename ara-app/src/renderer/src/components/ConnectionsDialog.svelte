<script lang="ts">
  import { untrack } from 'svelte';
  import type { McpServerSummary } from '../../../shared/ipc';
  import type { AraAppStore } from '../lib/appStore.svelte';
  import { navigateTabs } from '../lib/tabKeys';
  import AraServerForm from './AraServerForm.svelte';
  import McpServerForm from './McpServerForm.svelte';
  import McpServerList from './McpServerList.svelte';

  let { store }: { store: AraAppStore } = $props();
  const uid = $props.id();
  let dialog: HTMLDialogElement;
  let tab = $state(0);
  let edit = $state<McpServerSummary | 'new' | null>(null);

  $effect(() => {
    if (dialog && !dialog.open) {
      dialog.showModal();
      untrack(() => void store.mcp.refresh());
    }
  });

  function select(index: number) {
    if (tab !== index) edit = null;
    tab = index;
  }

  function close() {
    dialog.returnValue = '';
    edit = null;
    store.connectionsOpen = false;
  }
</script>

<dialog bind:this={dialog} class="console-dialog" aria-labelledby={`${uid}-title`} onclose={close}>
  <header class="console-dialog-heading">
    <h1 id={`${uid}-title`}>Connections</h1>
    <!-- svelte-ignore a11y_autofocus -->
    <button type="button" class="console-button" autofocus onclick={() => dialog.close()}>Close</button>
  </header>
  <div class="console-tabs" role="tablist" tabindex="-1" aria-label="Connection settings" onkeydown={(event) => navigateTabs(event, select)}>
    {#each ['MCP Servers', 'Ara Server'] as label, index (label)}
      <button type="button" role="tab" id={`${uid}-tab-${index}`} aria-controls={`${uid}-panel-${index}`}
        aria-selected={index === tab} tabindex={index === tab ? 0 : -1} onclick={() => select(index)}>{label}</button>
    {/each}
  </div>

  <div class="panel" id={`${uid}-panel-0`} role="tabpanel" aria-labelledby={`${uid}-tab-0`} hidden={tab !== 0}>
    {#if tab === 0}
      {#key store.status?.activeEnv + ':' + store.status?.serverUrl}
        {#if edit}
          <McpServerForm store={store.mcp} server={edit === 'new' ? null : edit}
            sessionMemory={store.status?.storageMode === 'session-memory'} onBack={() => { edit = null; }} />
        {:else}
          <div class="actions">
            <button type="button" class="console-button" disabled={store.mcp.busy} onclick={() => void store.mcp.refresh()}>Refresh</button>
            <button type="button" class="console-button primary" disabled={store.mcp.busy || !store.connected}
              onclick={() => { store.mcp.error = ''; edit = 'new'; }}>Add MCP server</button>
          </div>
          <McpServerList store={store.mcp} onEdit={(server) => { store.mcp.error = ''; edit = server; }} />
        {/if}
      {/key}
      {#if store.mcp.error}<p class="console-error" role="alert">{store.mcp.error}</p>{/if}
      {#if store.mcp.syncWarning}<p role="status">{store.mcp.syncWarning}</p>{/if}
    {/if}
  </div>
  <div class="panel" id={`${uid}-panel-1`} role="tabpanel" aria-labelledby={`${uid}-tab-1`} hidden={tab !== 1}>
    {#if tab === 1}<AraServerForm {store} />{/if}
  </div>
</dialog>

<style>
  .panel { padding-block-start: var(--sp-3); }
  .actions { display: flex; flex-wrap: wrap; justify-content: end; gap: var(--sp-2); margin-block-end: var(--sp-3); }
</style>
