<script lang="ts">
  import type { IconName } from '../lib/icons';
  import {
    COARSE_POINTER_MEDIA_QUERY,
    captureOpener,
    isCoarsePointer,
    restoreOpener,
    watchMedia,
  } from '../lib/sheet';
  import { AUTO_SETTLE_DAY_CHOICES, type SidebarLayout } from '../lib/threadLifecycle';
  import { attachBackdropLightDismiss } from '../lib/timeline';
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
  import Icon from './Icon.svelte';

  interface Props {
    open: boolean;
    initialTab?: SettingsTabId;
    authToken: string;
    authRequired: boolean;
    /** Opt-in: keep a copy of the token in localStorage so it survives an installed-app relaunch. */
    rememberToken?: boolean;
    theme: ThemeChoice;
    preset: PresetChoice;
    customThemes?: CustomThemeMeta[];
    customizationStyles?: WebAssetMeta[];
    customizationScripts?: WebAssetMeta[];
    customizationErrors?: Array<{ source: string; error: string }>;
    permissionMode: PermissionMode | string;
    workspaceName?: string | null;
    plugins: PluginSummary[];
    pluginErrors?: PluginLoadError[];
    untrustedItems?: string[];
    extensionsSnapshot?: ExtensionsSnapshot | null;
    extensionsLoading?: boolean;
    extensionsError?: string | null;
    extensionsBusyKey?: string | null;
    onClose: () => void;
    onSaveToken: (token: string, remember: boolean) => void;
    onThemeChange: (theme: ThemeChoice) => void;
    onPresetChange: (preset: PresetChoice) => void;
    onPermissionModeChange?: (mode: PermissionMode) => void;
    onReloadPlugins: () => void;
    onRefreshExtensions?: () => void;
    onTogglePlugin?: (name: string, enabled: boolean, scope: 'user' | 'workspace') => void;
    onToggleMcpServer?: (name: string, enabled: boolean, scope?: 'user' | 'workspace') => void;
    onConnectMcpServer?: (name: string, reconnect: boolean) => void;
    onReconnectAllMcp?: () => void;
    onTrustWorkspace?: (scope: 'workspace' | 'mcp') => void;
    onRevokeTrust?: () => void;
    /** Idle threads settle after this many days; `null` = never. */
    autoSettleDays?: number | null;
    sidebarLayout?: SidebarLayout;
    onSidebarLayoutChange?: (layout: SidebarLayout) => void;
    onAutoSettleChange?: (days: number | null) => void;
  }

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
  }: Props = $props();

  const TABS: Array<{ id: SettingsTabId; label: string; icon: IconName }> = [
    { id: 'general', label: 'General', icon: 'settings' },
    { id: 'appearance', label: 'Appearance', icon: 'sun' },
    { id: 'plugins', label: 'Plugins', icon: 'layers' },
    { id: 'mcp', label: 'MCP', icon: 'zap' },
  ];

  const PERMISSION_MODES: Array<{ id: PermissionMode; label: string; hint: string }> = [
    { id: 'auto', label: 'Auto', hint: 'Approve sensitive tool calls interactively' },
    { id: 'full', label: 'Full access', hint: 'Run tools without interactive prompts' },
    { id: 'read-only', label: 'Read-only', hint: 'Block mutating workspace actions' },
  ];

  const supportsNativeSwitch =
    typeof HTMLInputElement !== 'undefined' && 'switch' in HTMLInputElement.prototype;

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

  interface BeforeInstallPromptEvent extends Event {
    prompt: () => Promise<void>;
    userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }>;
  }

  let deferredInstallPrompt: BeforeInstallPromptEvent | null = $state(null);
  let installing = $state(false);
  let installStatus = $state('');
  let isStandalone = $state(false);
  const supportsWebInstall =
    typeof Navigator !== 'undefined' &&
    typeof (Navigator.prototype as { install?: () => Promise<void> }).install === 'function';
  const canInstallApp = $derived(
    !isStandalone && (supportsWebInstall || deferredInstallPrompt !== null),
  );

  $effect(() => {
    if (typeof window === 'undefined') return;
    isStandalone =
      window.matchMedia?.('(display-mode: standalone)').matches ||
      Boolean((navigator as { standalone?: boolean }).standalone);
    const onBeforeInstall = (event: Event) => {
      event.preventDefault();
      deferredInstallPrompt = event as BeforeInstallPromptEvent;
    };
    const onInstalled = () => {
      deferredInstallPrompt = null;
      isStandalone = true;
      installStatus = 'Ara was installed.';
    };
    window.addEventListener('beforeinstallprompt', onBeforeInstall);
    window.addEventListener('appinstalled', onInstalled);
    return () => {
      window.removeEventListener('beforeinstallprompt', onBeforeInstall);
      window.removeEventListener('appinstalled', onInstalled);
    };
  });

  async function handleInstallApp() {
    if (installing) return;
    installing = true;
    installStatus = '';
    try {
      if (supportsWebInstall) {
        const nav = navigator as Navigator & { install: () => Promise<void> };
        await nav.install();
        installStatus = 'Ara was installed or opened.';
        isStandalone = true;
      } else if (deferredInstallPrompt) {
        const promptEvent = deferredInstallPrompt;
        deferredInstallPrompt = null;
        await promptEvent.prompt();
        const { outcome } = await promptEvent.userChoice;
        installStatus =
          outcome === 'accepted' ? 'Ara was installed.' : 'Installation canceled.';
      }
    } catch (err) {
      const name = err instanceof Error ? err.name : '';
      installStatus =
        name === 'AbortError'
          ? 'Installation was canceled.'
          : 'Installation could not start.';
    } finally {
      installing = false;
    }
  }

  const SCHEMES: Array<{ id: ThemeChoice; label: string; icon: IconName }> = [
    { id: 'system', label: 'System', icon: 'monitor' },
    { id: 'light', label: 'Light', icon: 'sun' },
    { id: 'dark', label: 'Dark', icon: 'moon' },
  ];

  const BUILTIN_PRESETS: Array<{ id: PresetChoice; label: string; note: string }> = [
    { id: 't3-slate', label: 'T3 Code', note: 'Neutral near-black' },
    { id: 'omarchy', label: 'Omarchy', note: 'Tokyo Night' },
    { id: 'paper', label: 'Paper', note: 'Warm ink' },
  ];

  function customThemeModes(t: CustomThemeMeta): Array<'light' | 'dark'> {
    if (Array.isArray(t.modes) && t.modes.length > 0) return t.modes;
    return [t.dark ? 'dark' : 'light'];
  }

  function customThemeNote(t: CustomThemeMeta): string {
    const modes = customThemeModes(t);
    if (modes.includes('light') && modes.includes('dark')) return 'Light & dark';
    return modes[0] === 'dark' ? 'Dark only' : 'Light only';
  }

  const allPresets = $derived([
    ...BUILTIN_PRESETS,
    ...customThemes.map((t) => ({
      id: t.id,
      label: t.label,
      note: customThemeNote(t),
    })),
  ]);

  const activeSingleModeTheme = $derived.by(() => {
    const match = customThemes.find((t) => t.id === preset);
    if (!match) return null;
    const modes = customThemeModes(match);
    return modes.length === 1 ? { label: match.label, mode: modes[0] } : null;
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

  const activePermissionHint = $derived(
    PERMISSION_MODES.find((m) => m.id === permissionMode)?.hint ?? '',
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

<dialog
  bind:this={dialogEl}
  class="modal-dialog settings-dialog mobile-sheet"
  {...{ closedby: 'any' } as Record<string, string>}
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
      hidden={activeTab !== 'general' ? ('until-found' as unknown as boolean) : undefined}
    >
      <div class="panel-inner">
        {#if onSidebarLayoutChange}
          <fieldset class="section fieldset-reset">
            <legend class="field-label">Sidebar threads</legend>
            <div class="segmented-track two-up">
              {#each [{ id: 'inbox', label: 'Inbox' }, { id: 'folders', label: 'Project folders' }] as const as opt}
                <label class="segmented-item">
                  <input
                    type="radio"
                    name="sidebar-layout"
                    class="visually-hidden"
                    value={opt.id}
                    checked={sidebarLayout === opt.id}
                    onchange={() => onSidebarLayoutChange(opt.id)}
                  />
                  <span>{opt.label}</span>
                </label>
              {/each}
            </div>
            <p class="hint">
              Inbox lists every project's threads together, with working threads folded into their own
              section. Project folders groups them under each project.
            </p>
          </fieldset>
        {/if}

        {#if onAutoSettleChange}
          <div class="section">
            <label for="auto-settle-select" class="field-label">Settle inactive threads</label>
            <select
              id="auto-settle-select"
              class="field-input"
              value={autoSettleDays === null ? 'off' : String(autoSettleDays)}
              onchange={(e) => {
                const v = e.currentTarget.value;
                onAutoSettleChange(v === 'off' ? null : Number(v));
              }}
            >
              {#each AUTO_SETTLE_DAY_CHOICES as days}
                <option value={days === null ? 'off' : String(days)}>
                  {days === null ? 'Never' : days === 1 ? 'After 1 day' : `After ${days} days`}
                </option>
              {/each}
            </select>
            <p class="hint">
              Threads with no activity for this long move to Settled in the sidebar. New activity brings
              them back; pinned and unread threads stay put.
            </p>
          </div>
        {/if}

        {#if onPermissionModeChange}
          <fieldset class="section fieldset-reset">
            <legend class="field-label">Permission policy</legend>
            <div class="segmented-track">
              {#each PERMISSION_MODES as opt}
                <label class="segmented-item">
                  <input
                    type="radio"
                    class="visually-hidden"
                    name="ara-permission-mode"
                    value={opt.id}
                    checked={permissionMode === opt.id}
                    onchange={() => onPermissionModeChange(opt.id)}
                  />
                  <span>{opt.label}</span>
                </label>
              {/each}
            </div>
            {#if activePermissionHint}
              <p class="hint">{activePermissionHint}</p>
            {/if}
          </fieldset>
        {:else}
          <div class="section">
            <div class="meta-row">
              <span class="field-label">Permission policy</span>
              <span class="chip" data-tone="muted">{permissionMode}</span>
            </div>
          </div>
        {/if}

        <form class="section" onsubmit={handleTokenSubmit}>
          <label for="bearer-token-input" class="field-label">
            Server Bearer token {authRequired ? '(required)' : '(optional)'}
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
          <label class="remember-row">
            <input type="checkbox" bind:checked={rememberDraft} />
            <span>Remember on this device</span>
          </label>
          <p class="hint">
            {#if rememberDraft}
              Kept in this browser's localStorage until you turn this off or clear the token. Trusted
              <code>.ara/web/</code> customizations can read it.
            {:else}
              Stored only for this session; an installed app asks again after it is closed.
            {/if}
          </p>
        </form>

        {#if canInstallApp || installStatus}
          <div class="section">
            <div class="meta-row">
              <span class="field-label">App installation</span>
              {#if canInstallApp}
                <button
                  type="button"
                  class="btn btn-sm"
                  aria-disabled={installing ? 'true' : undefined}
                  onclick={handleInstallApp}
                >
                  <span>Install Ara</span>
                </button>
              {/if}
            </div>
            {#if installStatus}
              <p class="hint" role="status">{installStatus}</p>
            {/if}
          </div>
        {/if}
      </div>
    </div>

    <!-- Appearance tab -->
    <div
      bind:this={panelEls.appearance}
      role="tabpanel"
      id="settings-panel-appearance"
      aria-labelledby="settings-tab-appearance"
      class="settings-panel"
      hidden={activeTab !== 'appearance' ? ('until-found' as unknown as boolean) : undefined}
    >
      <div class="panel-inner">
        <fieldset class="section fieldset-reset">
          <legend class="field-label">Color scheme</legend>
          <div class="segmented-track">
            {#each SCHEMES as s}
              <label class="segmented-item">
                <input
                  type="radio"
                  class="visually-hidden"
                  name="ara-theme-mode"
                  value={s.id}
                  checked={theme === s.id}
                  onchange={() => onThemeChange(s.id)}
                />
                <Icon name={s.icon} size={14} />
                <span>{s.label}</span>
              </label>
            {/each}
          </div>
          {#if activeSingleModeTheme}
            <p class="hint">
              {activeSingleModeTheme.label} only defines a {activeSingleModeTheme.mode} palette.
            </p>
          {/if}
        </fieldset>

        <fieldset class="section fieldset-reset">
          <legend class="field-label">Theme preset</legend>
          <div class="preset-grid">
            {#each allPresets as p}
              <label class="preset-card" data-preset={p.id}>
                <input
                  type="radio"
                  class="visually-hidden"
                  name="ara-theme-preset"
                  value={p.id}
                  checked={preset === p.id}
                  onchange={() => onPresetChange(p.id)}
                />
                <span class="swatch-preview" aria-hidden="true">
                  <span class="swatch-sidebar"></span>
                  <span class="swatch-canvas">
                    <span class="swatch-dot"></span>
                    <span class="swatch-line"></span>
                  </span>
                </span>
                <span class="preset-label">{p.label}</span>
                <span class="preset-note">{p.note}</span>
              </label>
            {/each}
          </div>
          {#if activeSingleModeTheme}
            <p class="hint">
              {activeSingleModeTheme.label} only defines a {activeSingleModeTheme.mode} palette.
            </p>
          {/if}
        </fieldset>

        <div class="section">
          <div class="meta-row">
            <span class="field-label">
              Web customizations ({customizationStyles.length + customizationScripts.length})
            </span>
            <button
              type="button"
              class="btn btn-sm"
              disabled={extensionsBusyKey === 'reload'}
              onclick={onReloadPlugins}
            >
              <Icon name="refresh-cw" size={13} />
              <span>Reload</span>
            </button>
          </div>
          {#if customizationStyles.length === 0 && customizationScripts.length === 0}
            <p class="hint">
              No custom CSS or scripts active. Place <code>.css</code> or <code>.js</code> files in
              <code>~/.ara/web/</code> or trusted <code>.ara/web/</code> directories.
            </p>
          {:else}
            <ul class="item-list">
              {#each customizationStyles as asset (asset.id)}
                <li class="item-row">
                  <div class="item-main">
                    <span class="item-title">{asset.name}</span>
                    <span class="item-sub">Stylesheet · {asset.source}</span>
                  </div>
                  <span class="chip" data-tone="muted">CSS</span>
                </li>
              {/each}
              {#each customizationScripts as asset (asset.id)}
                <li class="item-row">
                  <div class="item-main">
                    <span class="item-title">{asset.name}</span>
                    <span class="item-sub">ESM script · {asset.source}</span>
                  </div>
                  <span class="chip" data-tone="muted">JS</span>
                </li>
              {/each}
            </ul>
          {/if}
          {#if customizationErrors.length > 0}
            <div class="callout" data-tone="error" role="alert">
              {#each customizationErrors as err}
                <p class="callout-line"><strong>{err.source}:</strong> {err.error}</p>
              {/each}
            </div>
          {/if}
          {#if resolvedUntrustedItems.some((item) => item.includes('.ara/web'))}
            <div class="callout" data-tone="warning">
              <p class="callout-line">
                Workspace <code>.ara/web/</code> customizations are gated until this workspace is trusted.
              </p>
              <button type="button" class="btn btn-sm" onclick={() => selectTab('plugins')}>
                Review workspace trust
              </button>
            </div>
          {/if}
        </div>
      </div>
    </div>

    <!-- Plugins tab -->
    <div
      bind:this={panelEls.plugins}
      role="tabpanel"
      id="settings-panel-plugins"
      aria-labelledby="settings-tab-plugins"
      class="settings-panel"
      hidden={activeTab !== 'plugins' ? ('until-found' as unknown as boolean) : undefined}
    >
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
    </div>

    <!-- MCP tab -->
    <div
      bind:this={panelEls.mcp}
      role="tabpanel"
      id="settings-panel-mcp"
      aria-labelledby="settings-tab-mcp"
      class="settings-panel"
      hidden={activeTab !== 'mcp' ? ('until-found' as unknown as boolean) : undefined}
    >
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

  .panel-inner {
    padding: var(--sp-4);
    display: flex;
    flex-direction: column;
    gap: var(--sp-5);
  }

  :global(:root[data-keyboard-open='true']) .dialog-header,
  :global(:root[data-vv-pinned='true']) .dialog-header {
    min-block-size: 2.5rem;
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

  .fieldset-reset {
    border: 0;
    padding: 0;
    margin: 0;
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

  .preset-grid {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: var(--sp-2);
  }

  .preset-card {
    --text: var(--ink);
    --text-muted: color-mix(in oklab, var(--ink) 74%, var(--canvas));
    --border: color-mix(in oklab, var(--ink) 14%, transparent);
    --border-faint: color-mix(in oklab, var(--ink) 8%, transparent);
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: var(--sp-1);
    padding: var(--sp-2);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--canvas);
    color: var(--text);
    cursor: pointer;
    transition:
      border-color var(--dur-1) var(--ease-out),
      scale var(--dur-1) var(--ease-out);
  }

  @media (hover: hover) {
    .preset-card:hover {
      border-color: var(--border-strong);
    }
  }

  .preset-card:active {
    scale: 0.98;
  }

  .preset-card:has(input:checked) {
    outline: 2px solid var(--ring);
    outline-offset: -1px;
    border-color: transparent;
  }

  .swatch-preview {
    inline-size: 100%;
    block-size: 2.5rem;
    border-radius: var(--r-sm);
    border: 1px solid var(--border);
    overflow: hidden;
    display: grid;
    grid-template-columns: 30% 1fr;
  }

  .swatch-sidebar {
    background: var(--sidebar);
    border-inline-end: 1px solid var(--border-faint);
  }

  .swatch-canvas {
    background: var(--canvas);
    padding: 6px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
  }

  .swatch-dot {
    inline-size: 8px;
    block-size: 8px;
    border-radius: var(--r-full);
    background: var(--accent);
  }

  .swatch-line {
    inline-size: 72%;
    block-size: 4px;
    border-radius: var(--r-full);
    background: var(--ink);
    opacity: 0.35;
  }

  .preset-label {
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--text);
  }

  .preset-note {
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .inline-row {
    display: flex;
    gap: var(--sp-2);
  }

  .btn-group {
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
  }

  .remember-row {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-2);
    min-block-size: var(--target-size);
    font-size: var(--text-sm);
    color: var(--text);
    cursor: pointer;
  }

  .remember-row input {
    inline-size: 1.125rem;
    block-size: 1.125rem;
    accent-color: var(--accent);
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
