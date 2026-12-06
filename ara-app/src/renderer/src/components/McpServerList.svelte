<script lang="ts">
  import type { McpServerSummary } from '../../../shared/ipc';
  import type { McpConnectionsStore } from '../lib/mcpConnections.svelte';

  let { store, onEdit }: { store: McpConnectionsStore; onEdit: (server: McpServerSummary) => void } = $props();
  const uid = $props.id();
</script>

<ul class="servers">
  {#each store.servers as server, i (server.name)}
    {@const id = `${uid}-enabled-${i}`}
    {@const localOnly = server.transport === 'stdio' && !store.allowStdio}
    <li>
      <div class="server-head">
        <strong>{server.name}</strong>
        <span class="chip">{server.transport === 'in_process' ? 'In-process' : server.transport}</span>
        <span class="state" data-state={server.state}>{server.state.replaceAll('_', ' ')}</span>
      </div>
      {#if server.target}<div class="target">{server.target}</div>{/if}
      {#if server.toolCount !== null}<small>{server.toolCount} {server.toolCount === 1 ? 'tool' : 'tools'}</small>{/if}
      {#if server.state !== 'credentials_required' && server.managedSecrets &&
          (server.headerNames.length || server.envNames.length) && !server.hasCredentials}
        <small class="warning">Credentials required</small>
      {/if}
      {#if server.lastError}<p class="console-error">{server.lastError}</p>{/if}
      <div class="actions">
        {#if server.scope !== 'runtime'}
          <div class="toggle">
            <input {id} type="checkbox" checked={server.enabled} disabled={store.busy || (localOnly && !server.enabled)}
              onchange={(event) => {
                const input = event.currentTarget;
                void store.setEnabled(server, input.checked).then((ok) => { if (!ok) input.checked = server.enabled; });
              }} />
            <label for={id}>Enabled</label>
          </div>
        {/if}
        <button type="button" class="console-button" disabled={store.busy || !server.enabled || localOnly}
          onclick={() => void store.reconnect(server.name)}>Reconnect</button>
        {#if server.scope === 'user' && (server.transport === 'http' || server.transport === 'stdio')}
          <button type="button" class="console-button" disabled={store.busy || localOnly} onclick={() => onEdit(server)}>Edit</button>
        {/if}
      </div>
    </li>
  {:else}
    {#if !store.busy}<li class="empty">No MCP servers configured.</li>{/if}
  {/each}
</ul>

<style>
  .servers { list-style: none; display: grid; gap: var(--sp-2); margin: 0; padding: 0; }
  li { border: 1px solid var(--border); border-radius: var(--r-md); padding: var(--sp-3); display: grid; gap: var(--sp-1); }
  .server-head, .actions, .toggle { display: flex; gap: var(--sp-2); flex-wrap: wrap; align-items: center; }
  .server-head strong, .target { overflow-wrap: anywhere; }
  .target { color: var(--text-muted); font-family: var(--font-mono); font-size: var(--text-xs); }
  small, .state, .chip, .empty, .toggle { color: var(--text-muted); font-size: var(--text-xs); }
  .chip { text-transform: uppercase; border: 1px solid var(--border); border-radius: var(--r-sm); padding-inline: var(--sp-1); }
  .state { display: flex; align-items: center; gap: var(--sp-1); margin-inline-start: auto; }
  .state::before { content: ''; inline-size: .55em; block-size: .55em; border-radius: 50%; background: currentColor; }
  .state[data-state='connected'] { color: var(--ok); }
  .state[data-state='error'], .state[data-state='failed'] { color: var(--err); }
  .warning { color: var(--warn); }
  .actions { margin-block-start: var(--sp-1); }
  .console-error { margin: 0; }
</style>
