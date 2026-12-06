<script lang="ts">
  import type { SettingsProps } from './types';
  import type { PermissionMode } from '../../lib/types';
  import { AUTO_SETTLE_DAY_CHOICES, type SidebarLayout } from '../../lib/threadLifecycle';

  interface Props extends Pick<SettingsProps, 'authRequired' | 'permissionMode' | 'onPermissionModeChange' | 'onSidebarLayoutChange' | 'onAutoSettleChange'> {
    sidebarLayout: SidebarLayout;
    autoSettleDays: number | null;
    tokenDraft: string;
    rememberDraft: boolean;
    handleTokenSubmit: (event: SubmitEvent) => void;
  }

  let {
    authRequired,
    permissionMode,
    onPermissionModeChange,
    onSidebarLayoutChange,
    onAutoSettleChange,
    sidebarLayout,
    autoSettleDays,
    tokenDraft = $bindable(),
    rememberDraft = $bindable(),
    handleTokenSubmit,
  }: Props = $props();

  const PERMISSION_MODES: Array<{ id: PermissionMode; label: string; hint: string }> = [
    { id: 'auto', label: 'Auto', hint: 'Approve sensitive tool calls interactively' },
    { id: 'full', label: 'Full access', hint: 'Run tools without interactive prompts' },
    { id: 'read-only', label: 'Read-only', hint: 'Block mutating workspace actions' },
  ];

  const activePermissionHint = $derived(
    PERMISSION_MODES.find((m) => m.id === permissionMode)?.hint ?? '',
  );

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
</script>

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
</style>
