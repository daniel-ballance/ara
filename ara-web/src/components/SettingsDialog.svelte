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
    PluginLoadError,
    PluginSummary,
    PresetChoice,
    ThemeChoice,
  } from '../lib/types';
  import Icon from './Icon.svelte';

  interface Props {
    open: boolean;
    authToken: string;
    authRequired: boolean;
    /** Opt-in: keep a copy of the token in localStorage so it survives an installed-app relaunch. */
    rememberToken?: boolean;
    theme: ThemeChoice;
    preset: PresetChoice;
    customThemes?: CustomThemeMeta[];
    permissionMode: string;
    plugins: PluginSummary[];
    pluginErrors?: PluginLoadError[];
    untrustedItems?: string[];
    onClose: () => void;
    onSaveToken: (token: string, remember: boolean) => void;
    onThemeChange: (theme: ThemeChoice) => void;
    onPresetChange: (preset: PresetChoice) => void;
    onReloadPlugins: () => void;
    /** Idle threads settle after this many days; `null` = never. */
    autoSettleDays?: number | null;
    sidebarLayout?: SidebarLayout;
    onSidebarLayoutChange?: (layout: SidebarLayout) => void;
    onAutoSettleChange?: (days: number | null) => void;
  }

  let {
    open,
    authToken,
    authRequired,
    rememberToken = false,
    theme,
    preset,
    customThemes = [],
    permissionMode,
    plugins,
    pluginErrors = [],
    untrustedItems = [],
    onClose,
    onSaveToken,
    onThemeChange,
    onPresetChange,
    onReloadPlugins,
    autoSettleDays = null,
    sidebarLayout = 'inbox',
    onSidebarLayoutChange,
    onAutoSettleChange,
  }: Props = $props();

  let dialogEl: HTMLDialogElement | undefined = $state();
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

  $effect(() => {
    if (!dialogEl) return;
    return attachBackdropLightDismiss(dialogEl);
  });

  $effect(() => {
    if (!dialogEl) return;
    if (open && !dialogEl.open) {
      tokenDraft = authToken;
      rememberDraft = rememberToken;
      openerEl = captureOpener();
      dialogEl.showModal();
    } else if (!open && dialogEl.open) {
      dialogEl.close();
    }
  });

  function handleClose() {
    if (dialogEl) dialogEl.returnValue = '';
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
  class="modal-dialog mobile-sheet"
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
    <h2 id="settings-dialog-title">Settings &amp; appearance</h2>
    <button
      type="button"
      class="icon-btn"
      onclick={() => dialogEl?.close()}
      aria-label="Close"
    >
      <Icon name="x" size={16} />
    </button>
  </header>

  <div class="dialog-body">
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

    <div class="section">
      {#if canInstallApp || installStatus}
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
      {/if}
      <div class="meta-row">
        <span class="field-label">Permission policy</span>
        <span class="chip" data-tone="muted">{permissionMode}</span>
      </div>
      <div class="meta-row">
        <span class="field-label">Core plugins ({plugins.length})</span>
        <button type="button" class="btn btn-sm" onclick={onReloadPlugins}>
          <Icon name="refresh-cw" size={13} />
          <span>Reload</span>
        </button>
      </div>
      {#if plugins.length > 0}
        <ul class="plugin-list">
          {#each plugins as p}
            <li>
              <span class="plugin-name">{p.name}</span>
              {#if p.commands && p.commands.length > 0}
                <span class="plugin-cmds">{p.commands.join(', ')}</span>
              {/if}
            </li>
          {/each}
        </ul>
      {/if}
      {#if pluginErrors.length > 0}
        <p class="hint" role="alert">
          {pluginErrors.length} extension error(s): {pluginErrors[0].source} — {pluginErrors[0].error}
        </p>
      {/if}
      {#if untrustedItems.length > 0}
        <p class="hint">
          Untrusted workspace items gated ({untrustedItems.join(', ')}). Run <code>/trust</code> to approve.
        </p>
      {/if}
    </div>
  </div>
</dialog>

<style>
  .dialog-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    min-block-size: 3rem;
    padding-inline: var(--sp-4) var(--sp-3);
    border-block-end: 1px solid var(--border-faint);
    flex-shrink: 0;
  }

  .dialog-header h2 {
    font-size: var(--text-base);
    font-weight: 600;
  }

  .dialog-body {
    flex: 1;
    min-block-size: 0;
    padding: var(--sp-4);
    display: flex;
    flex-direction: column;
    gap: var(--sp-5);
    overflow-y: auto;
    overscroll-behavior-y: contain;
  }

  :global(:root[data-keyboard-open='true']) .dialog-header,
  :global(:root[data-vv-pinned='true']) .dialog-header {
    min-block-size: 2.5rem;
  }

  :global(:root[data-keyboard-open='true']) .dialog-body,
  :global(:root[data-vv-pinned='true']) .dialog-body {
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

  .plugin-list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
  }

  .plugin-list li {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: var(--sp-2);
    padding-block: var(--sp-1h);
    border-block-end: 1px solid var(--border-faint);
    font-size: var(--text-xs);
  }

  .plugin-list li:last-child {
    border-block-end: 0;
  }

  .plugin-name {
    font-weight: 500;
  }

  .plugin-cmds {
    font-family: var(--font-mono);
    color: var(--text-muted);
  }
</style>
