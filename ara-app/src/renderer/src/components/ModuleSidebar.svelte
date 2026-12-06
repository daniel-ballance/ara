<script lang="ts">
  import type { AraAppStore } from '../lib/appStore.svelte';
  import SidebarChatList from './SidebarChatList.svelte';

  let { store }: { store: AraAppStore } = $props();
</script>

<nav class="shell-sidebar" aria-label="Workspaces">
  <button type="button" class="console-button primary" onclick={() => store.openNewChat()}>+ New chat</button>
  <div class="workspace-list">
    <section aria-label="Modules">
      <h2>Modules</h2>
      <ul>
        {#each store.templates as template (template.name)}
          <li>
            <button type="button" class="module" aria-current={store.activeModuleId === template.name ? 'page' : undefined}
              data-testid={`module-nav-${template.name}`} onclick={() => void store.openModule(template.name)}>
              <span class="dot" aria-hidden="true"></span><span>{template.title || template.name}</span>
            </button>
          </li>
        {:else}
          <li class="empty">No saved modules</li>
        {/each}
      </ul>
    </section>
    <SidebarChatList chats={store.recentChats} active={store.workspace?.kind === 'chat' ? store.workspace.threadId : null}
      onOpen={(id) => void store.openChat(id)} />
  </div>
  <footer>
    <div class="status" data-connected={store.connected}>
      <span class="dot" aria-hidden="true"></span>
      <span>{store.reconnecting ? 'Reconnecting' : store.connected ? store.status?.activeEnv ?? 'Connected' : 'Disconnected'}</span>
    </div>
    <button type="button" class="console-button connections" onclick={() => { store.connectionsOpen = true; }}>
      Connections
      {#if store.mcp.hasErrors}<span class="dot error" role="img" aria-label="MCP connection error"></span>{/if}
    </button>
  </footer>
</nav>

<style>
  .shell-sidebar { grid-area: sidebar; display: flex; flex-direction: column; min-block-size: 0; padding: var(--sp-3); gap: var(--sp-3); border-inline-end: 1px solid var(--border-faint); background: var(--surface); }
  .workspace-list { display: grid; align-content: start; gap: var(--sp-3); flex: 1; min-block-size: 0; overflow-y: auto; overscroll-behavior: contain; padding: 2px; }
  h2 { margin: 0 0 var(--sp-1); color: var(--text-muted); font-size: var(--text-xs); }
  ul { display: grid; list-style: none; margin: 0; padding: 0; }
  .module { inline-size: 100%; display: flex; align-items: center; text-align: start; gap: var(--sp-2); background: transparent; border: 1px solid transparent; border-radius: var(--r-md); padding: var(--sp-2); font-size: var(--text-sm); cursor: pointer; }
  .module span:last-child { overflow-wrap: anywhere; }
  .dot { flex: none; inline-size: .5rem; block-size: .5rem; border-radius: 50%; background: var(--text-muted); }
  .module .dot { visibility: hidden; background: var(--accent); }
  .module[aria-current='page'] .dot { visibility: visible; }
  .module:hover, .module[aria-current='page'] { background: var(--surface-raised); }
  .module[aria-current='page'] { border-color: var(--accent); }
  .empty, .status { color: var(--text-muted); font-size: var(--text-xs); }
  .empty { padding: var(--sp-2); }
  footer { display: grid; gap: var(--sp-2); border-block-start: 1px solid var(--border-faint); padding-block-start: var(--sp-2); }
  .connections, .status { display: flex; align-items: center; gap: var(--sp-2); }
  .status[data-connected='true'] .dot { background: var(--ok); }
  .error { background: var(--err); }
  .connections .dot { margin-inline-start: auto; }
</style>
