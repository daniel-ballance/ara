<script lang="ts">
  import type { SettingsProps } from './settings/types';
  import type { IconName } from '../lib/icons';
  import {
    COARSE_POINTER_MEDIA_QUERY,
    captureOpener,
    isCoarsePointer,
    restoreOpener,
    watchMedia,
    attachBackdropLightDismiss,
  } from '../lib/sheet';
  import type {
    CustomThemeMeta,
    ExtensionPluginItem,
    ExtensionsSnapshot,
    PermissionMode,
    PluginLoadError,
    PluginSummary,
    PresetChoice,
    SettingsTabId,
    ThemeChoice,
    WebAssetMeta,
  } from '../lib/types';
  import GeneralPanel from './settings/GeneralPanel.svelte';
  import AppearancePanel from './settings/AppearancePanel.svelte';
  import PluginsPanel from './settings/PluginsPanel.svelte';
  import McpPanel from './settings/McpPanel.svelte';
  import Icon from './Icon.svelte';

  let {
    open,
    initialTab = 'general',
    authToken,
    authRequired,
    rememberToken = false,
    theme,
    preset,
    customThemes = [],
    customizationStyles = [],
    customizationScripts = [],
    customizationErrors = [],
    permissionMode,
    workspaceName = null,
    plugins,
    pluginErrors = [],
    untrustedItems = [],
    extensionsSnapshot = null,
    extensionsLoading = false,
    extensionsError = null,
    extensionsBusyKey = null,
    onClose,
    onSaveToken,
    onThemeChange,
    onPresetChange,
    onPermissionModeChange,
    onReloadPlugins,
    onRefreshExtensions,
    onTogglePlugin,
    onToggleMcpServer,
    onConnectMcpServer,
    onReconnectAllMcp,
    onTrustWorkspace,
    onRevokeTrust,
    autoSettleDays = null,
    sidebarLayout = 'inbox',
    onSidebarLayoutChange,
    onAutoSettleChange,
  }: SettingsProps = $props();

  const TABS: Array<{ id: SettingsTabId; label: string; icon: IconName }> = [
    { id: 'general', label: 'General', icon: 'settings' },
    { id: 'appearance', label: 'Appearance', icon: 'sun' },
    { id: 'plugins', label: 'Plugins', icon: 'layers' },
    { id: 'mcp', label: 'MCP', icon: 'zap' },
  ];

  let dialogEl: HTMLDialogElement | undefined = $state();
  let tabButtonEls: Array<HTMLButtonElement | undefined> = $state([]);
  let panelEls: Partial<Record<SettingsTabId, HTMLDivElement | undefined>> = $state({});
  let selectedTab = $state<SettingsTabId | null>(null);
  const activeTab = $derived<SettingsTabId>(selectedTab ?? initialTab);
  let pluginScope = $state<'user' | 'workspace'>('user');
  let trustConfirmAction = $state<'trust' | 'revoke' | null>(null);
  let tokenDraft = $state('');
  let rememberDraft = $state(false);
  let coarsePointer = $state(isCoarsePointer());
  let openerEl: HTMLElement | null = null;

  $effect(() => {
    return watchMedia(COARSE_POINTER_MEDIA_QUERY, (matches) => {
      coarsePointer = matches;
    });
  });

  const resolvedWorkspaceName = $derived(
    extensionsSnapshot?.workspaceName || workspaceName || null,
  );

  const resolvedTrusted = $derived(extensionsSnapshot?.trusted ?? false);
  const resolvedUntrustedItems = $derived(
    extensionsSnapshot ? extensionsSnapshot.untrustedItems : untrustedItems,
  );
  const resolvedPluginErrors = $derived(
    extensionsSnapshot ? extensionsSnapshot.pluginErrors : pluginErrors,
  );

  const resolvedPlugins = $derived.by((): ExtensionPluginItem[] => {
    if (extensionsSnapshot) return extensionsSnapshot.plugins;
    return plugins.map((p) => ({
      name: p.name,
      description: p.description ?? '',
      source: p.source ?? 'builtin',
      sourceLabel: p.source ?? 'builtin',
      enabled: true,
      configurable: p.name !== 'ara',
      workspaceOverride: null,
      commands: p.commands ?? [],
      actions: p.actions ?? [],
      capabilityCount: p.capability_count ?? 0,
      hasStatusChips: Boolean(p.has_status_chips),
    }));
  });

  const mcpServers = $derived(extensionsSnapshot?.mcp.servers ?? []);
  const mcpPluginEnabled = $derived(extensionsSnapshot?.mcp.pluginEnabled ?? true);
  const mcpUntrustedFile = $derived(extensionsSnapshot?.mcp.untrustedProjectFile ?? false);
  const mcpRecentEvents = $derived(extensionsSnapshot?.mcp.recentEvents ?? []);
  const activeMcpCount = $derived(mcpServers.filter((s) => s.enabled).length);
  const mcpHasError = $derived(mcpServers.some((s) => s.state === 'error'));

  const pluginsTabNeedsAttention = $derived(
    resolvedPluginErrors.length > 0 || resolvedUntrustedItems.length > 0,
  );
  const mcpTabNeedsAttention = $derived(
    mcpUntrustedFile || !mcpPluginEnabled || mcpHasError,
  );


  $effect(() => {
    if (!resolvedTrusted && pluginScope === 'workspace') {
      pluginScope = 'user';
    }
  });

  $effect(() => {
    if (!dialogEl) return;
    return attachBackdropLightDismiss(dialogEl);
  });

  function hiddenUntilFound(node: HTMLElement, hidden: boolean) {
    const sync = (isHidden: boolean) => {
      if (isHidden) {
        node.setAttribute('hidden', 'until-found');
      } else {
        node.removeAttribute('hidden');
      }
    };
    sync(hidden);
    return { update: sync };
  }

  // Sync hidden="until-found" find-in-page matches to the active tab.
  $effect(() => {
    const cleanups: Array<() => void> = [];
    for (const tab of TABS) {
      const panel = panelEls[tab.id];
      if (!panel) continue;
      const onMatch = () => {
        selectTab(tab.id, false);
      };
      panel.addEventListener('beforematch', onMatch);
      cleanups.push(() => panel.removeEventListener('beforematch', onMatch));
    }
    return () => {
      for (const fn of cleanups) fn();
    };
  });

  $effect(() => {
    if (!dialogEl) return;
    if (open && !dialogEl.open) {
      selectedTab = null;
      trustConfirmAction = null;
      tokenDraft = authToken;
      rememberDraft = rememberToken;
      openerEl = captureOpener();
      dialogEl.showModal();
      onRefreshExtensions?.();
    } else if (!open && dialogEl.open) {
      dialogEl.close();
    }
  });

  function selectTab(id: SettingsTabId, scrollIntoView = true) {
    selectedTab = id;
    trustConfirmAction = null;
    if (scrollIntoView) {
      const idx = TABS.findIndex((t) => t.id === id);
      const btn = tabButtonEls[idx];
      if (btn && typeof btn.scrollIntoView === 'function') {
        btn.scrollIntoView({ block: 'nearest', inline: 'nearest' });
      }
    }
  }

  function handleTabKeydown(event: KeyboardEvent, index: number) {
    let nextIndex: number | null = null;
    if (event.key === 'ArrowRight') {
      nextIndex = (index + 1) % TABS.length;
    } else if (event.key === 'ArrowLeft') {
      nextIndex = (index - 1 + TABS.length) % TABS.length;
    } else if (event.key === 'Home') {
      nextIndex = 0;
    } else if (event.key === 'End') {
      nextIndex = TABS.length - 1;
    }
    if (nextIndex === null) return;
    event.preventDefault();
    const nextTab = TABS[nextIndex];
    selectTab(nextTab.id);
    tabButtonEls[nextIndex]?.focus();
  }

  function handleClose() {
    if (dialogEl) dialogEl.returnValue = '';
    trustConfirmAction = null;
    const opener = openerEl;
    openerEl = null;
    onClose();
    queueMicrotask(() => restoreOpener(opener, dialogEl));
  }

  function handleTokenSubmit(event: SubmitEvent) {
    event.preventDefault();
    onSaveToken(tokenDraft, rememberDraft);
    dialogEl?.close();
  }

</script>

<dialog
  bind:this={dialogEl}
  class="modal-dialog settings-dialog mobile-sheet"
  closedby="any"
  aria-labelledby="settings-dialog-title"
  onclose={handleClose}
>
  <!-- svelte-ignore a11y_autofocus -->
  <header
    class="dialog-header"
    tabindex="-1"
    data-sheet-focus-root=""
    autofocus={coarsePointer ? true : undefined}
  >
    <div class="header-title-group">
      <h2 id="settings-dialog-title">Settings</h2>
      {#if resolvedWorkspaceName}
        <span class="chip workspace-chip" data-tone="muted">{resolvedWorkspaceName}</span>
      {/if}
    </div>
    <button
      type="button"
      class="icon-btn"
      onclick={() => dialogEl?.close()}
      aria-label="Close"
    >
      <Icon name="x" size={16} />
    </button>
  </header>

  <div
    class="settings-tablist"
    role="tablist"
    aria-label="Settings sections"
    {...{ focusgroup: 'tablist nomemory' } as Record<string, string>}
  >
    {#each TABS as tab, idx (tab.id)}
      {@const selected = activeTab === tab.id}
      <button
        bind:this={tabButtonEls[idx]}
        type="button"
        role="tab"
        id={`settings-tab-${tab.id}`}
        class="settings-tab"
        aria-selected={selected ? 'true' : 'false'}
        tabindex={selected ? 0 : -1}
        {...(selected ? ({ focusgroupstart: '' } as Record<string, string>) : {})}
        onclick={() => selectTab(tab.id)}
        onkeydown={(e) => handleTabKeydown(e, idx)}
      >
        <Icon name={tab.icon} size={14} />
        <span>{tab.label}</span>
        {#if tab.id === 'plugins' && pluginsTabNeedsAttention}
          <span class="tab-dot" data-tone="warning" aria-label="Needs attention"></span>
        {:else if tab.id === 'mcp' && mcpTabNeedsAttention}
          <span
            class="tab-dot"
            data-tone={mcpHasError ? 'error' : 'warning'}
            aria-label="Needs attention"
          ></span>
        {:else if tab.id === 'mcp' && mcpServers.length > 0}
          <span class="tab-count">{activeMcpCount}/{mcpServers.length}</span>
        {/if}
      </button>
    {/each}
  </div>

  <div class="dialog-body">
    <!-- General tab -->
    <div
      bind:this={panelEls.general}
      role="tabpanel"
      id="settings-panel-general"
      aria-labelledby="settings-tab-general"
      class="settings-panel"
      use:hiddenUntilFound={activeTab !== 'general'}
    >
      <GeneralPanel
        {authRequired}
        {permissionMode}
        {onPermissionModeChange}
        {onSidebarLayoutChange}
        {onAutoSettleChange}
        {sidebarLayout}
        {autoSettleDays}
        bind:tokenDraft
        bind:rememberDraft
        {handleTokenSubmit}
      />
    </div>

    <!-- Appearance tab -->
    <div
      bind:this={panelEls.appearance}
      role="tabpanel"
      id="settings-panel-appearance"
      aria-labelledby="settings-tab-appearance"
      class="settings-panel"
      use:hiddenUntilFound={activeTab !== 'appearance'}
    >
      <AppearancePanel
        {theme}
        {preset}
        {onThemeChange}
        {onPresetChange}
        {onReloadPlugins}
        {customThemes}
        {customizationStyles}
        {customizationScripts}
        {customizationErrors}
        {extensionsBusyKey}
        {resolvedUntrustedItems}
        {selectTab}
      />
    </div>

    <!-- Plugins tab -->
    <div
      bind:this={panelEls.plugins}
      role="tabpanel"
      id="settings-panel-plugins"
      aria-labelledby="settings-tab-plugins"
      class="settings-panel"
      use:hiddenUntilFound={activeTab !== 'plugins'}
    >
      <PluginsPanel
        {onTrustWorkspace}
        {onRevokeTrust}
        {onReloadPlugins}
        {onTogglePlugin}
        {resolvedWorkspaceName}
        {resolvedTrusted}
        {resolvedUntrustedItems}
        {resolvedPluginErrors}
        {resolvedPlugins}
        {extensionsSnapshot}
        {extensionsLoading}
        {extensionsError}
        {extensionsBusyKey}
        bind:trustConfirmAction
        bind:pluginScope
      />
    </div>

    <!-- MCP tab -->
    <div
      bind:this={panelEls.mcp}
      role="tabpanel"
      id="settings-panel-mcp"
      aria-labelledby="settings-tab-mcp"
      class="settings-panel"
      use:hiddenUntilFound={activeTab !== 'mcp'}
    >
      <McpPanel
        {onReloadPlugins}
        {onTogglePlugin}
        {onTrustWorkspace}
        {extensionsLoading}
        {extensionsSnapshot}
        {onReconnectAllMcp}
        {onConnectMcpServer}
        {onToggleMcpServer}
        {mcpServers}
        {mcpRecentEvents}
        {activeMcpCount}
        {mcpUntrustedFile}
        {mcpPluginEnabled}
        {extensionsBusyKey}
      />
    </div>
  </div>
</dialog>

<style>
  @media (width > 34rem) {
    .settings-dialog {
      inline-size: min(92vw, 38rem);
      block-size: min(80dvh, 40rem);
      max-block-size: min(85dvh, 46rem);
    }
  }

  @media (max-width: 34rem) {
    .settings-dialog {
      block-size: min(78dvh, calc(var(--vv-height, var(--shell-height, 100dvh)) - 1rem));
    }
  }

  .dialog-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    min-block-size: 3rem;
    padding-inline: var(--sp-4) var(--sp-3);
    flex-shrink: 0;
  }

  .header-title-group {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    min-inline-size: 0;
  }

  .dialog-header h2 {
    font-size: var(--text-base);
    font-weight: 600;
  }

  .workspace-chip {
    max-inline-size: 12rem;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .settings-tablist {
    display: flex;
    align-items: stretch;
    gap: var(--sp-1);
    padding-inline: var(--sp-4);
    border-block-end: 1px solid var(--border-faint);
    overflow-x: auto;
    scrollbar-width: none;
    scroll-snap-type: inline proximity;
    flex-shrink: 0;
  }

  .settings-tablist::-webkit-scrollbar {
    display: none;
  }

  .settings-tab {
    position: relative;
    flex: none;
    scroll-snap-align: start;
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1h);
    min-block-size: max(2.25rem, var(--target-size));
    padding-inline: var(--sp-2h);
    border: 0;
    background: transparent;
    color: var(--text-muted);
    font-size: var(--text-xs);
    font-weight: 500;
    cursor: pointer;
    transition: color var(--dur-1) var(--ease-out);
  }

  @media (hover: hover) {
    .settings-tab:hover {
      color: var(--text);
    }
  }

  .settings-tab:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
    border-radius: var(--r-sm);
  }

  .settings-tab[aria-selected='true'] {
    color: var(--accent);
  }

  .settings-tab[aria-selected='true']::after {
    content: '';
    position: absolute;
    inset: auto 0 0;
    border-block-end: 2px solid var(--accent);
  }

  .tab-dot {
    inline-size: 6px;
    block-size: 6px;
    border-radius: var(--r-full);
    background: var(--warn);
  }

  .tab-dot[data-tone='error'] {
    background: var(--err);
  }

  .tab-count {
    font-size: var(--text-2xs);
    font-family: var(--font-mono);
    color: var(--text-muted);
  }

  .dialog-body {
    flex: 1;
    min-block-size: 0;
    overflow-y: auto;
    overscroll-behavior-y: contain;
    display: block;
  }

  /* Keep padding/margins off the panel element itself so hidden="until-found" renders 0px height. */
  .settings-panel {
    min-inline-size: 0;
  }

  .settings-panel[hidden] {
    pointer-events: none;
  }

  :global(:root[data-keyboard-open='true']) .dialog-header,
  :global(:root[data-vv-pinned='true']) .dialog-header {
    min-block-size: 2.5rem;
  }
</style>
