<script lang="ts">
  import type { SettingsProps } from './types';
  import Icon from '../Icon.svelte';
  import type { PluginLoadError, ExtensionPluginItem, ExtensionsSnapshot } from '../../lib/types';

  interface Props extends Pick<SettingsProps, 'onTrustWorkspace' | 'onRevokeTrust' | 'onReloadPlugins' | 'onTogglePlugin'> {
    resolvedWorkspaceName: string | null;
    resolvedTrusted: boolean;
    resolvedUntrustedItems: string[];
    resolvedPluginErrors: PluginLoadError[];
    resolvedPlugins: ExtensionPluginItem[];
    extensionsSnapshot: ExtensionsSnapshot | null;
    extensionsLoading: boolean;
    extensionsError: string | null;
    extensionsBusyKey: string | null;
    trustConfirmAction: "trust" | "revoke" | null;
    pluginScope: "user" | "workspace";
  }

  let {
    onTrustWorkspace,
    onRevokeTrust,
    onReloadPlugins,
    onTogglePlugin,
    resolvedWorkspaceName,
    resolvedTrusted,
    resolvedUntrustedItems,
    resolvedPluginErrors,
    resolvedPlugins,
    extensionsSnapshot,
    extensionsLoading,
    extensionsError,
    extensionsBusyKey,
    trustConfirmAction = $bindable(),
    pluginScope = $bindable(),
  }: Props = $props();

  const supportsNativeSwitch =
    typeof HTMLInputElement !== 'undefined' && 'switch' in HTMLInputElement.prototype;
</script>

<div class="panel-inner">
  <div class="meta-row">
    <span class="field-label">
      Workspace trust {resolvedWorkspaceName ? `· ${resolvedWorkspaceName}` : ''}
    </span>
    <span class="chip" data-tone={resolvedTrusted ? 'success' : resolvedUntrustedItems.length > 0 ? 'warning' : 'muted'}>
      {resolvedTrusted ? 'Trusted' : 'Untrusted'}
    </span>
  </div>

  <div class="surface-card" data-tone={resolvedUntrustedItems.length > 0 && !resolvedTrusted ? 'warning' : 'neutral'}>
    {#if resolvedTrusted}
      <p class="card-copy">
        Project-local plugins, <code>.mcp.json</code>, and <code>.ara/web/</code> customizations are allowed for this workspace.
      </p>
      {#if onRevokeTrust}
        <div class="card-actions">
          {#if trustConfirmAction === 'revoke'}
            <button
              type="button"
              class="btn btn-sm btn-danger"
              disabled={extensionsBusyKey === 'trust'}
              onclick={() => {
                trustConfirmAction = null;
                onRevokeTrust();
              }}
            >
              Revoke &amp; reload
            </button>
            <button
              type="button"
              class="btn btn-sm"
              onclick={() => (trustConfirmAction = null)}
            >
              Cancel
            </button>
          {:else}
            <button
              type="button"
              class="btn btn-sm"
              disabled={extensionsBusyKey === 'trust'}
              onclick={() => (trustConfirmAction = 'revoke')}
            >
              <Icon name="lock" size={13} />
              <span>Revoke trust</span>
            </button>
          {/if}
        </div>
      {/if}
    {:else}
      {#if resolvedUntrustedItems.length > 0}
        <p class="card-copy">
          Gated project items in this workspace:
        </p>
        <div class="tag-list">
          {#each resolvedUntrustedItems as item}
            <code class="tag-pill">{item}</code>
          {/each}
        </div>
      {:else}
        <p class="card-copy">
          Project-local executable extensions are blocked until you approve this workspace.
        </p>
      {/if}
      {#if onTrustWorkspace}
        <div class="card-actions">
          {#if trustConfirmAction === 'trust'}
            <button
              type="button"
              class="btn btn-sm btn-primary"
              disabled={extensionsBusyKey === 'trust'}
              onclick={() => {
                trustConfirmAction = null;
                onTrustWorkspace('workspace');
              }}
            >
              Approve &amp; reload
            </button>
            <button
              type="button"
              class="btn btn-sm"
              onclick={() => (trustConfirmAction = null)}
            >
              Cancel
            </button>
          {:else}
            <button
              type="button"
              class="btn btn-sm btn-primary"
              disabled={extensionsBusyKey === 'trust'}
              onclick={() => (trustConfirmAction = 'trust')}
            >
              <Icon name="shield" size={13} />
              <span>Trust workspace</span>
            </button>
          {/if}
        </div>
      {/if}
    {/if}
  </div>

  <div class="section">
    <div class="meta-row">
      <span class="field-label">Core plugins ({resolvedPlugins.length})</span>
      <button
        type="button"
        class="btn btn-sm"
        disabled={extensionsBusyKey === 'reload'}
        onclick={onReloadPlugins}
      >
        <Icon name="refresh-cw" size={13} />
        <span>{extensionsBusyKey === 'reload' ? 'Reloading…' : 'Reload'}</span>
      </button>
    </div>

    {#if resolvedTrusted && onTogglePlugin}
      <div class="scope-row">
        <span class="hint">Write toggles to</span>
        <div class="segmented-track two-up scope-track">
          <label class="segmented-item scope-item">
            <input
              type="radio"
              class="visually-hidden"
              name="plugin-toggle-scope"
              value="user"
              checked={pluginScope === 'user'}
              onchange={() => (pluginScope = 'user')}
            />
            <span>Global</span>
          </label>
          <label class="segmented-item scope-item">
            <input
              type="radio"
              class="visually-hidden"
              name="plugin-toggle-scope"
              value="workspace"
              checked={pluginScope === 'workspace'}
              onchange={() => (pluginScope = 'workspace')}
            />
            <span>Workspace</span>
          </label>
        </div>
      </div>
    {/if}

    {#if extensionsLoading && !extensionsSnapshot}
      <p class="hint">Loading extension details…</p>
    {/if}
    {#if extensionsError}
      <div class="callout" data-tone="error" role="alert">
        <p class="callout-line">{extensionsError}</p>
      </div>
    {/if}

    {#if resolvedPlugins.length === 0}
      <p class="hint">No plugins discovered.</p>
    {:else}
      <ul class="item-list">
        {#each resolvedPlugins as p (p.name)}
          {@const rowBusy = extensionsBusyKey === `plugin:${p.name}` || extensionsBusyKey === 'reload'}
          <li class="item-row" data-disabled={!p.enabled}>
            <div class="item-main">
              <div class="item-title-line">
                <span class="item-title">{p.name}</span>
                <span class="chip" data-tone="muted">{p.source}</span>
                {#if p.workspaceOverride !== null}
                  <span class="chip" data-tone="info">workspace</span>
                {/if}
              </div>
              {#if p.description}
                <span class="item-sub">{p.description}</span>
              {/if}
              {#if p.commands.length > 0 || p.capabilityCount > 0}
                <span class="item-meta">
                  {#if p.commands.length > 0}
                    <span class="mono">{p.commands.join(', ')}</span>
                  {/if}
                  {#if p.commands.length > 0 && p.capabilityCount > 0}
                    <span>·</span>
                  {/if}
                  {#if p.capabilityCount > 0}
                    <span>{p.capabilityCount} {p.capabilityCount === 1 ? 'capability' : 'capabilities'}</span>
                  {/if}
                </span>
              {/if}
            </div>
            <div class="item-control">
              {#if p.configurable && onTogglePlugin}
                <label class="switch-label">
                  <span class="visually-hidden">
                    {p.enabled ? `Disable ${p.name}` : `Enable ${p.name}`}
                  </span>
                  <input
                    type="checkbox"
                    role="switch"
                    class="toggle-switch"
                    data-native-switch={supportsNativeSwitch ? 'true' : 'false'}
                    {...{ switch: '' } as Record<string, string>}
                    checked={p.enabled}
                    disabled={rowBusy}
                    onchange={(e) => onTogglePlugin(p.name, e.currentTarget.checked, pluginScope)}
                  />
                </label>
              {:else}
                <span class="chip" data-tone="muted">Core</span>
              {/if}
            </div>
          </li>
        {/each}
      </ul>
    {/if}

    {#if resolvedPluginErrors.length > 0}
      <div class="callout" data-tone="error" role="alert">
        <p class="callout-title">
          {resolvedPluginErrors.length} extension {resolvedPluginErrors.length === 1 ? 'error' : 'errors'}
        </p>
        {#each resolvedPluginErrors as err}
          <p class="callout-line"><code>{err.source}</code> — {err.error}</p>
        {/each}
      </div>
    {/if}
  </div>

  {#if extensionsSnapshot && extensionsSnapshot.prompts.length > 0}
    <div class="section">
      <span class="field-label">Prompt templates ({extensionsSnapshot.prompts.length})</span>
      <ul class="item-list">
        {#each extensionsSnapshot.prompts as tpl (tpl.name)}
          <li class="item-row">
            <div class="item-main">
              <div class="item-title-line">
                <span class="item-title mono">/{tpl.name}</span>
                <span class="chip" data-tone="muted">{tpl.source}</span>
              </div>
              {#if tpl.description}
                <span class="item-sub">{tpl.description}</span>
              {/if}
            </div>
          </li>
        {/each}
      </ul>
    </div>
  {/if}

  {#if extensionsSnapshot && extensionsSnapshot.packages.length > 0}
    <div class="section">
      <span class="field-label">Installed packages ({extensionsSnapshot.packages.length})</span>
      <ul class="item-list">
        {#each extensionsSnapshot.packages as pkg (pkg.name)}
          <li class="item-row">
            <div class="item-main">
              <div class="item-title-line">
                <span class="item-title">{pkg.name}</span>
                <span class="chip" data-tone="muted">{pkg.version}</span>
                <span class="chip" data-tone={pkg.in_overlay ? 'info' : 'muted'}>
                  {pkg.in_overlay ? 'overlay' : 'host'}
                </span>
              </div>
              {#if pkg.plugins.length > 0 || pkg.resources.length > 0}
                <span class="item-meta">
                  {#if pkg.plugins.length > 0}
                    <span>plugins: {pkg.plugins.join(', ')}</span>
                  {/if}
                  {#if pkg.resources.length > 0}
                    <span>resources: {pkg.resources.join(', ')}</span>
                  {/if}
                </span>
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

  .segmented-track {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 2px;
    padding: 3px;
    border-radius: var(--r-md);
    background: var(--wash-hover);
  }

  .segmented-track.two-up {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .segmented-item {
    justify-content: center;
    gap: var(--sp-1h);
    min-block-size: max(var(--h-control-sm), var(--target-size));
    border-radius: var(--r-sm);
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--text-muted);
    transition:
      background-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  .segmented-item:has(input:checked) {
    background: var(--surface-raised);
    color: var(--text);
    box-shadow: var(--shadow-float);
  }

  .segmented-item:has(input:focus-visible) {
    outline: 2px solid var(--ring);
    outline-offset: 1px;
  }

  .segmented-item:active {
    background: var(--wash-press);
  }

  .scope-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
  }

  .scope-track {
    inline-size: auto;
    min-inline-size: 11rem;
  }

  .scope-item {
    min-block-size: 1.75rem;
    padding-inline: var(--sp-2);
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

  .tag-list {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-1);
  }

  .tag-pill {
    font-size: var(--text-2xs);
    padding: 2px 6px;
    border-radius: var(--r-sm);
    background: var(--wash-hover);
    color: var(--text);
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

  .callout-title {
    margin: 0;
    font-weight: 600;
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

  .item-meta {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-1);
    font-size: var(--text-2xs);
    color: var(--text-muted);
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
