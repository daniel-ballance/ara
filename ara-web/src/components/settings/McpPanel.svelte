<script lang="ts">
  import type { SettingsProps } from './types';
  import Icon from '../Icon.svelte';
  import type { McpServerItem, McpRecentEvent } from '../../lib/types';

  interface Props extends Pick<SettingsProps, 'onReconnectAllMcp' | 'onConnectMcpServer' | 'onToggleMcpServer' | 'onReloadPlugins' | 'onTogglePlugin' | 'onTrustWorkspace' | 'extensionsLoading' | 'extensionsSnapshot'> {
    mcpServers: McpServerItem[];
    mcpRecentEvents: McpRecentEvent[];
    activeMcpCount: number;
    mcpUntrustedFile: boolean;
    mcpPluginEnabled: boolean;
    extensionsBusyKey: string | null;
  }

  let {
    onReconnectAllMcp,
    onConnectMcpServer,
    onToggleMcpServer,
    onReloadPlugins,
    onTogglePlugin,
    onTrustWorkspace,
    extensionsLoading,
    extensionsSnapshot,
    mcpServers,
    mcpRecentEvents,
    activeMcpCount,
    mcpUntrustedFile,
    mcpPluginEnabled,
    extensionsBusyKey,
  }: Props = $props();

  const supportsNativeSwitch =
    typeof HTMLInputElement !== 'undefined' && 'switch' in HTMLInputElement.prototype;

  function mcpStateLabel(state: string): string {
    if (state === 'connected') return 'Connected';
    if (state === 'error') return 'Error';
    if (state === 'disabled') return 'Disabled';
    return 'Idle';
  }

  function mcpStateTone(state: string): string {
    if (state === 'connected') return 'success';
    if (state === 'error') return 'error';
    if (state === 'disabled') return 'muted';
    return 'info';
  }
</script>

<div class="panel-inner">
  <div class="meta-row">
    <span class="field-label">
      MCP servers ({mcpServers.length})
    </span>
    <div class="btn-group">
      {#if activeMcpCount > 0 && mcpPluginEnabled && onReconnectAllMcp}
        <button
          type="button"
          class="btn btn-sm"
          disabled={extensionsBusyKey === 'mcp:reconnect-all'}
          onclick={onReconnectAllMcp}
        >
          <Icon name="refresh-cw" size={13} />
          <span>{extensionsBusyKey === 'mcp:reconnect-all' ? 'Reconnecting…' : 'Reconnect all'}</span>
        </button>
      {/if}
      <button
        type="button"
        class="btn btn-sm"
        disabled={extensionsBusyKey === 'reload'}
        onclick={onReloadPlugins}
      >
        <span>Reload</span>
      </button>
    </div>
  </div>

  {#if !mcpPluginEnabled}
    <div class="callout" data-tone="warning">
      <p class="callout-line">
        The built-in <code>mcp</code> extension is currently disabled.
      </p>
      {#if onTogglePlugin}
        <button
          type="button"
          class="btn btn-sm btn-primary"
          disabled={extensionsBusyKey === 'plugin:mcp'}
          onclick={() => onTogglePlugin('mcp', true, 'user')}
        >
          Enable MCP extension
        </button>
      {/if}
    </div>
  {/if}

  {#if mcpUntrustedFile}
    <div class="surface-card" data-tone="warning">
      <p class="card-copy">
        This workspace contains an untrusted <code>.mcp.json</code> file. Approve it to load project MCP servers.
      </p>
      {#if onTrustWorkspace}
        <div class="card-actions">
          <button
            type="button"
            class="btn btn-sm btn-primary"
            disabled={extensionsBusyKey === 'trust'}
            onclick={() => onTrustWorkspace('mcp')}
          >
            <Icon name="shield" size={13} />
            <span>Trust .mcp.json</span>
          </button>
          <button
            type="button"
            class="btn btn-sm"
            disabled={extensionsBusyKey === 'trust'}
            onclick={() => onTrustWorkspace('workspace')}
          >
            Trust full workspace
          </button>
        </div>
      {/if}
    </div>
  {/if}

  {#if extensionsLoading && !extensionsSnapshot}
    <p class="hint">Loading MCP server status…</p>
  {:else if mcpServers.length === 0}
    <p class="hint">
      No MCP servers configured. Add servers in <code>~/.config/ara/mcp.json</code> (global)
      or <code>.mcp.json</code> (workspace).
    </p>
  {:else}
    <ul class="item-list">
      {#each mcpServers as srv (srv.name)}
        {@const toggleBusy = extensionsBusyKey === `mcp:${srv.name}` || extensionsBusyKey === 'reload'}
        {@const connBusy =
          extensionsBusyKey === `mcp-connect:${srv.name}` ||
          extensionsBusyKey === 'mcp:reconnect-all'}
        <li class="item-row mcp-row" data-disabled={!srv.enabled}>
          <div class="item-main">
            <div class="item-title-line">
              <span class="item-title">{srv.name}</span>
              <span class="chip" data-tone={mcpStateTone(srv.state)}>
                {mcpStateLabel(srv.state)}
              </span>
              <span class="chip" data-tone="muted">{srv.scope}</span>
              <span class="chip" data-tone="muted">{srv.transport}</span>
            </div>
            {#if srv.target}
              <span class="item-sub mono target-text">{srv.target}</span>
            {/if}
            {#if srv.pendingTasks > 0 || srv.events.length > 0}
              <span class="item-meta">
                {#if srv.pendingTasks > 0}
                  <span>{srv.pendingTasks} active {srv.pendingTasks === 1 ? 'job' : 'jobs'}</span>
                {/if}
                {#if srv.pendingTasks > 0 && srv.events.length > 0}
                  <span>·</span>
                {/if}
                {#if srv.events.length > 0}
                  <span>events: {srv.events.join(', ')}</span>
                {/if}
              </span>
            {/if}
            {#if srv.lastError}
              <p class="inline-error" role="alert">{srv.lastError}</p>
            {/if}
          </div>
          <div class="item-control mcp-controls">
            {#if srv.enabled && mcpPluginEnabled && onConnectMcpServer}
              <button
                type="button"
                class="btn btn-sm"
                disabled={connBusy || toggleBusy}
                onclick={() => onConnectMcpServer(srv.name, srv.state === 'connected' || srv.state === 'error')}
              >
                {connBusy ? '…' : srv.state === 'connected' ? 'Reconnect' : 'Connect'}
              </button>
            {/if}
            {#if srv.canToggle && onToggleMcpServer}
              <label class="switch-label">
                <span class="visually-hidden">
                  {srv.enabled ? `Disable MCP server ${srv.name}` : `Enable MCP server ${srv.name}`}
                </span>
                <input
                  type="checkbox"
                  role="switch"
                  class="toggle-switch"
                  data-native-switch={supportsNativeSwitch ? 'true' : 'false'}
                  {...{ switch: '' } as Record<string, string>}
                  checked={srv.enabled}
                  disabled={toggleBusy || connBusy}
                  onchange={(e) =>
                    onToggleMcpServer(
                      srv.name,
                      e.currentTarget.checked,
                      srv.scope === 'runtime' ? undefined : srv.scope,
                    )}
                />
              </label>
            {/if}
          </div>
        </li>
      {/each}
    </ul>
  {/if}

  {#if mcpRecentEvents.length > 0}
    <div class="section">
      <span class="field-label">Recent push events</span>
      <ul class="item-list">
        {#each mcpRecentEvents as ev (`${ev.server}-${ev.eventId}-${ev.eventName}`)}
          <li class="item-row">
            <div class="item-main">
              <span class="item-title mono">{ev.server}/{ev.eventName}</span>
              {#if ev.eventId}
                <span class="item-sub mono">{ev.eventId}</span>
              {/if}
            </div>
          </li>
        {/each}
      </ul>
    </div>
  {/if}
</div>

<style>

  .panel-inner {
    padding: var(--sp-4);
    display: flex;
    flex-direction: column;
    gap: var(--sp-5);
  }

  :global(:root[data-keyboard-open='true']) .panel-inner,
  :global(:root[data-vv-pinned='true']) .panel-inner {
    padding: var(--sp-3);
    gap: var(--sp-3);
  }

  .section {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
  }

  .field-label {
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--text-muted);
    padding: 0;
  }

  .btn-group {
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
  }

  .hint {
    margin: 0;
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .meta-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
  }

  .surface-card {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
    padding: var(--sp-3);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--surface-raised);
  }

  .surface-card[data-tone='warning'] {
    border-color: color-mix(in oklab, var(--warn) 45%, var(--border));
    background: color-mix(in oklab, var(--warn) 8%, var(--surface-raised));
  }

  .card-copy {
    margin: 0;
    font-size: var(--text-xs);
    color: var(--text);
  }

  .card-actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-2);
  }

  .callout {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: var(--sp-1h);
    padding: var(--sp-2h) var(--sp-3);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    font-size: var(--text-xs);
  }

  .callout[data-tone='error'] {
    border-color: color-mix(in oklab, var(--err) 45%, var(--border));
    background: color-mix(in oklab, var(--err) 8%, var(--surface-raised));
  }

  .callout[data-tone='warning'] {
    border-color: color-mix(in oklab, var(--warn) 45%, var(--border));
    background: color-mix(in oklab, var(--warn) 8%, var(--surface-raised));
  }

  .callout-line {
    margin: 0;
    word-break: break-word;
  }

  .item-list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    overflow: hidden;
  }

  .item-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-3);
    padding: var(--sp-2h) var(--sp-3);
    border-block-end: 1px solid var(--border-faint);
    font-size: var(--text-xs);
  }

  .item-row:last-child {
    border-block-end: 0;
  }

  .item-row[data-disabled='true'] .item-main {
    opacity: 0.62;
  }

  .mcp-row {
    align-items: flex-start;
  }

  .item-main {
    display: flex;
    flex-direction: column;
    gap: 2px;
    min-inline-size: 0;
    flex: 1;
  }

  .item-title-line {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--sp-1h);
  }

  .item-title {
    font-weight: 600;
    color: var(--text);
  }

  .item-sub {
    font-size: var(--text-2xs);
    color: var(--text-muted);
    word-break: break-word;
  }

  .target-text {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .item-meta {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-1);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .inline-error {
    margin: 2px 0 0;
    font-size: var(--text-2xs);
    color: var(--err-text);
    word-break: break-word;
  }

  .mono {
    font-family: var(--font-mono);
  }

  .item-control {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    flex-shrink: 0;
  }

  .mcp-controls {
    padding-block-start: 1px;
  }

  .switch-label {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-inline-size: var(--target-size);
    min-block-size: var(--target-size);
    cursor: pointer;
  }

  .toggle-switch {
    accent-color: var(--accent);
    margin: 0;
    cursor: pointer;
  }

  .toggle-switch:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: 2px;
  }

  .toggle-switch:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }

  /* Accessible switch fallback for browsers without native <input type="checkbox" switch> */
  .toggle-switch[data-native-switch='false'] {
    appearance: none;
    position: relative;
    inline-size: 2.25rem;
    block-size: 1.25rem;
    border-radius: var(--r-full);
    background: var(--wash-press, color-mix(in oklab, var(--ink) 20%, transparent));
    border: 1px solid var(--border);
    transition:
      background-color var(--dur-1) var(--ease-out),
      border-color var(--dur-1) var(--ease-out);
  }

  .toggle-switch[data-native-switch='false']::before {
    content: '';
    position: absolute;
    inset-block-start: 2px;
    inset-inline-start: 2px;
    inline-size: calc(1.25rem - 6px);
    block-size: calc(1.25rem - 6px);
    border-radius: var(--r-full);
    background: var(--surface-overlay, #fff);
    box-shadow: 0 1px 2px rgb(0 0 0 / 0.2);
    transition: translate var(--dur-1) var(--ease-out);
  }

  .toggle-switch[data-native-switch='false']:checked {
    background: var(--accent);
    border-color: var(--accent);
  }

  .toggle-switch[data-native-switch='false']:checked::before {
    translate: 1rem 0;
  }

  @media (prefers-reduced-motion: reduce) {
    .toggle-switch[data-native-switch='false'],
    .toggle-switch[data-native-switch='false']::before {
      transition: none;
    }
  }
</style>
