<script lang="ts">
  import { onMount, tick } from 'svelte';
  import A2UISurface from './components/A2UISurface.svelte';
  import ChatHeader from './components/ChatHeader.svelte';
  import CommandPalette from './components/CommandPalette.svelte';
  import ComposerHost from './components/ComposerHost.svelte';
  import Icon from './components/Icon.svelte';
  import MessageRow from './components/MessageRow.svelte';
  import ModelDialog from './components/ModelDialog.svelte';
  import SettingsDialog from './components/SettingsDialog.svelte';
  import SidebarRail from './components/SidebarRail.svelte';
  import WorkGroup from './components/WorkGroup.svelte';
  import { formatPrettyModel } from './lib/format';
  import { store } from './lib/state.svelte';
  import {
    attachBackdropLightDismiss,
    formatDuration,
    groupTimelineRows,
  } from './lib/timeline';

  let modelDialogOpen = $state(false);
  let settingsDialogOpen = $state(false);
  let paletteOpen = $state(false);
  let mobileDrawerEl: HTMLDialogElement | undefined = $state();
  let timelineEl: HTMLElement | undefined = $state();
  let composerRef: ComposerHost | undefined = $state();

  // Smart follow-bottom scroll state owned strictly by .timeline-viewport
  let isFollowingBottom = $state(true);
  let workOverrides = $state<Record<string, boolean>>({});
  let allWorkExpanded = $state(false);

  // Elapsed timer for the single tail "Working…" indicator
  let elapsedMs = $state(0);

  // Mobile visualViewport pinning for iOS virtual keyboard clearance
  let vvPinned = $state(false);
  let shellHeight = $state<string | null>(null);
  let shellTop = $state<string | null>(null);

  const STARTER_PROMPTS = [
    'Summarize the repository layout and key entry points.',
    'Run the test suite and report any failures.',
    'Show me a live A2UI status card of this workspace.',
  ];

  const timelineRows = $derived.by(() => groupTimelineRows(store.items, store.isRunning));
  const hasWorkGroups = $derived(timelineRows.some((r) => r.rowKind === 'work'));
  const hasMessages = $derived(store.items.length > 0);
  const activeTitle = $derived(store.activeSessionTitle || 'New session');

  const connectionState = $derived(
    store.isRunning
      ? ('running' as const)
      : store.connected
        ? ('connected' as const)
        : store.connectionError
          ? ('error' as const)
          : ('idle' as const),
  );

  // Reset per-thread work overrides whenever thread changes
  $effect(() => {
    void store.threadId;
    workOverrides = {};
    allWorkExpanded = false;
    isFollowingBottom = true;
  });

  // Live elapsed counter while a run is active
  $effect(() => {
    if (!store.isRunning || !store.runStartedAtMs) {
      elapsedMs = 0;
      return;
    }
    const start = store.runStartedAtMs;
    elapsedMs = Math.max(0, Date.now() - start);
    const timer = window.setInterval(() => {
      elapsedMs = Math.max(0, Date.now() - start);
    }, 500);
    return () => window.clearInterval(timer);
  });

  // Attach Safari backdrop light-dismiss on the mobile drawer dialog
  $effect(() => {
    if (!mobileDrawerEl) return;
    return attachBackdropLightDismiss(mobileDrawerEl);
  });

  // Smart internal follow-bottom scrolling (never forces scroll once user scrolls up)
  $effect(() => {
    const count = store.items.length;
    const last = store.items[count - 1];
    const tailLen =
      last && (last.kind === 'assistant' || last.kind === 'reasoning') ? last.text.length : 0;
    const isRunning = store.isRunning;

    if (isFollowingBottom && (count > 0 || tailLen > 0 || isRunning)) {
      void tick().then(() => {
        if (timelineEl && isFollowingBottom) {
          timelineEl.scrollTop = timelineEl.scrollHeight;
        }
      });
    }
  });

  onMount(() => {
    store.applyThemeAttribute();
    void store.connect();

    // Coalesced visualViewport handling for iOS virtual keyboard when an input is focused
    const vv = window.visualViewport;
    let vvRaf: number | null = null;

    const isEditableFocused = () => {
      const el = document.activeElement;
      if (!el) return false;
      const tag = el.tagName;
      return tag === 'TEXTAREA' || tag === 'INPUT' || (el as HTMLElement).isContentEditable;
    };

    const syncViewport = () => {
      vvRaf = null;
      if (!vv) return;
      const mobile = window.matchMedia('(max-width: 59.99rem)').matches;
      const unzoomed = Math.abs(vv.scale - 1) < 0.05;
      const keyboardOpen = vv.height < window.innerHeight - 80;
      if (mobile && unzoomed && isEditableFocused() && keyboardOpen) {
        vvPinned = true;
        shellHeight = `${Math.round(vv.height)}px`;
        shellTop = `${Math.round(vv.offsetTop)}px`;
      } else {
        vvPinned = false;
        shellHeight = null;
        shellTop = null;
      }
    };

    const scheduleViewportSync = () => {
      if (vvRaf === null) vvRaf = requestAnimationFrame(syncViewport);
    };

    vv?.addEventListener('resize', scheduleViewportSync);
    vv?.addEventListener('scroll', scheduleViewportSync);
    document.addEventListener('focusin', scheduleViewportSync);
    document.addEventListener('focusout', scheduleViewportSync);

    return () => {
      if (vvRaf !== null) cancelAnimationFrame(vvRaf);
      vv?.removeEventListener('resize', scheduleViewportSync);
      vv?.removeEventListener('scroll', scheduleViewportSync);
      document.removeEventListener('focusin', scheduleViewportSync);
      document.removeEventListener('focusout', scheduleViewportSync);
      store.disconnect();
    };
  });

  function handleTimelineScroll() {
    if (!timelineEl) return;
    const distanceFromBottom =
      timelineEl.scrollHeight - timelineEl.scrollTop - timelineEl.clientHeight;
    isFollowingBottom = distanceFromBottom < 48;
  }

  function jumpToLatest() {
    isFollowingBottom = true;
    if (timelineEl) {
      timelineEl.scrollTo({ top: timelineEl.scrollHeight, behavior: 'smooth' });
    }
  }

  function openMobileDrawer() {
    if (mobileDrawerEl && !mobileDrawerEl.open) {
      mobileDrawerEl.showModal();
    }
  }

  function closeMobileDrawer() {
    if (mobileDrawerEl?.open) {
      mobileDrawerEl.close();
    }
  }

  function openModelPicker() {
    modelDialogOpen = true;
    void store.loadModels();
  }

  function openPalette() {
    paletteOpen = true;
    if (store.models.length === 0 && store.connected) {
      void store.loadModels();
    }
  }

  function toggleAllWork() {
    const next = !allWorkExpanded;
    allWorkExpanded = next;
    const updated: Record<string, boolean> = {};
    for (const row of timelineRows) {
      if (row.rowKind === 'work') {
        updated[row.id] = next;
      }
    }
    workOverrides = updated;
  }

  function handleWorkOverride(groupId: string, open: boolean) {
    workOverrides = { ...workOverrides, [groupId]: open };
  }

  function handleSubmitPrompt(text: string) {
    isFollowingBottom = true;
    void store.submitInput(text);
  }

  function handleReusePrompt(text: string) {
    store.composerDraft = text;
    composerRef?.focusInput();
  }

  let lastEscAt = 0;

  function handleWindowKeydown(event: KeyboardEvent) {
    if (event.isComposing || event.keyCode === 229) return;
    const mod = event.metaKey || event.ctrlKey;
    const key = event.key.toLowerCase();

    if (mod && key === 'k') {
      event.preventDefault();
      if (paletteOpen) paletteOpen = false;
      else openPalette();
      return;
    }

    if (mod && key === 'b') {
      event.preventDefault();
      if (window.matchMedia('(min-width: 60rem)').matches) {
        store.toggleSidebar();
      } else if (mobileDrawerEl?.open) {
        closeMobileDrawer();
      } else {
        openMobileDrawer();
      }
      return;
    }

    if (mod && event.shiftKey && key === 'o') {
      event.preventDefault();
      store.newSession();
      composerRef?.focusInput();
      return;
    }

    if (mod && event.shiftKey && key === 'm') {
      event.preventDefault();
      if (store.connected && !store.isRunning) openModelPicker();
      return;
    }

    if (mod && key === ',') {
      event.preventDefault();
      settingsDialogOpen = true;
      return;
    }

    if (mod && event.key === '.') {
      event.preventDefault();
      if (hasWorkGroups) toggleAllWork();
      return;
    }

    // Ignore unmodified keys when a modal dialog is open or user is typing in a field.
    const anyModalOpen =
      paletteOpen || modelDialogOpen || settingsDialogOpen || Boolean(mobileDrawerEl?.open);
    if (anyModalOpen) return;

    const activeEl = document.activeElement;
    const inInput =
      activeEl instanceof HTMLInputElement ||
      activeEl instanceof HTMLTextAreaElement ||
      (activeEl instanceof HTMLElement && activeEl.isContentEditable);

    if (event.key === 'Escape') {
      if (composerRef?.closeSlashMenu()) return;
      if (store.isRunning) {
        const now = Date.now();
        if (!store.composerDraft.trim() || now - lastEscAt < 1200) {
          lastEscAt = 0;
          store.cancelRun();
        } else {
          lastEscAt = now;
          store.announce('Press Escape again to stop generation');
        }
        return;
      }
      if (inInput && activeEl instanceof HTMLElement) {
        activeEl.blur();
      }
      return;
    }

    if (!mod && !event.altKey && event.key === '/' && !inInput && store.connected) {
      event.preventDefault();
      store.composerDraft = '/';
      composerRef?.focusInput();
    }
  }
</script>

<svelte:window onkeydown={handleWindowKeydown} />

<a href="#main-content" class="skip-link">Skip to conversation</a>

<div
  class="app-shell"
  data-sidebar-collapsed={store.sidebarCollapsed}
  data-vv-pinned={vvPinned}
  style:--shell-height={shellHeight ?? undefined}
  style:--shell-top={shellTop ?? undefined}
>
  <aside
    class="desktop-sidebar"
    data-slot="sidebar"
    aria-label="Sessions"
    aria-hidden={store.sidebarCollapsed}
  >
    <SidebarRail
      idPrefix="desktop"
      sessions={store.sessions}
      activeThreadId={store.threadId}
      isRunning={store.isRunning}
      loading={store.sessionsLoading}
      disabled={store.isRunning}
      workspaceName={store.workspaceName}
      gitBranch={store.gitBranch}
      agentName={store.agentName}
      authRequired={store.authRequired}
      {connectionState}
      onNew={() => {
        store.newSession();
        composerRef?.focusInput();
      }}
      onSelect={(id) => void store.openSession(id)}
      onDelete={(id) => void store.removeSession(id)}
      onSearch={(q) => void store.refreshSessions(q)}
      onOpenSettings={() => {
        settingsDialogOpen = true;
      }}
      onCollapse={() => store.toggleSidebar()}
    />
  </aside>

  <div class="workspace-column" data-workspace-area="conversation">
    <ChatHeader
      title={activeTitle}
      workspaceName={store.workspaceName}
      gitBranch={store.gitBranch}
      sidebarCollapsed={store.sidebarCollapsed}
      {hasMessages}
      {hasWorkGroups}
      {allWorkExpanded}
      isRunning={store.isRunning}
      authRequired={store.authRequired}
      {connectionState}
      onOpenMobileDrawer={openMobileDrawer}
      onToggleDesktopSidebar={() => store.toggleSidebar()}
      onOpenPalette={openPalette}
      onFork={() => void store.createFork()}
      onToggleAllWork={toggleAllWork}
      onOpenSettings={() => {
        settingsDialogOpen = true;
      }}
    />

    <main
      bind:this={timelineEl}
      id="main-content"
      class="timeline-viewport messages-timeline-scroll"
      onscroll={handleTimelineScroll}
    >
      <div class="transcript-inner">
        {#if !store.connected && store.connectionError}
          <section class="status-banner" role="alert">
            <div class="status-banner-icon">
              <Icon name={store.authRequired ? 'key-round' : 'triangle-alert'} size={16} />
            </div>
            <div class="status-banner-copy">
              <h2>{store.authRequired ? 'Authentication required' : 'Server disconnected'}</h2>
              <p>{store.connectionError}</p>
            </div>
            <div class="status-banner-actions">
              {#if store.authRequired}
                <button
                  type="button"
                  class="btn btn-primary btn-sm"
                  onclick={() => {
                    settingsDialogOpen = true;
                  }}
                >
                  Sign in
                </button>
              {/if}
              <button type="button" class="btn btn-sm" onclick={() => void store.connect()}>
                <Icon name="refresh-cw" size={13} />
                <span>Retry</span>
              </button>
            </div>
          </section>
        {/if}

        {#if timelineRows.length === 0 && store.connected}
          <section class="welcome-stage" aria-label="Getting started">
            <div class="welcome-copy">
              <h2>{store.workspaceName}</h2>
              <p>
                Connected via AG-UI 1.0 · <span class="welcome-model">{formatPrettyModel(store.modelLabel, store.modelDisplayName)}</span>
                {#if store.gitBranch}
                  · <code>{store.gitBranch}</code>
                {/if}
              </p>
            </div>
            <div class="starter-list">
              {#each STARTER_PROMPTS as prompt}
                <button
                  type="button"
                  class="starter-row"
                  disabled={store.isRunning}
                  onclick={() => handleSubmitPrompt(prompt)}
                >
                  <span>{prompt}</span>
                  <span class="starter-enter" aria-hidden="true">
                    <Icon name="corner-down-left" size={14} />
                  </span>
                </button>
              {/each}
            </div>
          </section>
        {/if}

        {#each timelineRows as row (row.id)}
          {#if row.rowKind === 'message'}
            <MessageRow
              role={row.item.kind}
              text={row.item.text}
              done={row.item.kind === 'assistant' ? row.item.done : true}
              onReusePrompt={row.item.kind === 'user' ? handleReusePrompt : undefined}
              onCopied={(msg) => store.announce(msg)}
            />
          {:else if row.rowKind === 'work'}
            <WorkGroup
              group={row}
              forcedOpen={workOverrides[row.id] ?? null}
              onToggleOverride={handleWorkOverride}
              onCopied={(msg) => store.announce(msg)}
            />
          {:else if row.rowKind === 'surface'}
            {#if row.item.kind === 'a2ui'}
              <A2UISurface
                surfaceId={row.item.id}
                title={row.item.title}
                components={row.item.components}
                raw={row.item.raw}
                disabled={store.isRunning}
                onAction={(sid, aid, label, payload) =>
                  void store.triggerA2UIAction(sid, aid, label, payload)}
                onCopied={(msg) => store.announce(msg)}
              />
            {:else}
              <section
                class="mcp-app-card"
                data-timeline-row-kind="surface"
                aria-label="MCP App {row.item.resourceUri}"
              >
                <div class="mcp-app-header">
                  <Icon name="app-window" size={14} />
                  <code>{row.item.resourceUri}</code>
                </div>
                <div class="mcp-app-body">
                  <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
                  <pre
                    class="code-scroll"
                    role="region"
                    aria-label="MCP App output"
                    tabindex="0"
                  ><code>{JSON.stringify(row.item.result, null, 2)}</code></pre>
                </div>
              </section>
            {/if}
          {:else if row.rowKind === 'notice'}
            <div class="notice-row" data-level={row.item.level} role="status">
              <span class="notice-icon" data-level={row.item.level}>
                <Icon
                  name={row.item.level === 'error'
                    ? 'circle-x'
                    : row.item.level === 'warning'
                      ? 'triangle-alert'
                      : 'info'}
                  size={14}
                />
              </span>
              <span>{row.item.text}</span>
            </div>
          {/if}
        {/each}

        {#if store.isRunning}
          <div class="working-tail" aria-live="off">
            <span class="working-spinner">
              <Icon name="loader-circle" size={14} class="spin" />
            </span>
            <span class="shimmer">Working…</span>
            {#if formatDuration(elapsedMs)}
              <span class="working-elapsed">{formatDuration(elapsedMs)}</span>
            {/if}
          </div>
        {/if}
      </div>
    </main>

    {#if !isFollowingBottom && timelineRows.length > 0}
      <button
        type="button"
        class="jump-latest-btn"
        onclick={jumpToLatest}
        aria-label="Jump to latest message"
      >
        <Icon name="arrow-down" size={14} />
        <span>Jump to latest</span>
      </button>
    {/if}

    <footer class="composer-dock">
      <ComposerHost
        bind:this={composerRef}
        draft={store.composerDraft}
        isRunning={store.isRunning}
        connected={store.connected}
        modelLabel={store.modelLabel}
        modelDisplayName={store.modelDisplayName}
        reasoningEffort={store.reasoningEffort}
        permissionMode={store.permissionMode}
        commands={store.commands}
        workspaceFiles={store.workspaceFiles}
        statusChips={store.statusChips}
        usage={store.usage}
        contextWindow={store.contextWindow}
        interrupts={store.pendingInterrupts}
        askUser={store.pendingAskUser}
        onDraftChange={(next) => {
          store.composerDraft = next;
        }}
        onSubmit={handleSubmitPrompt}
        onCancel={() => store.cancelRun()}
        onOpenModelPicker={openModelPicker}
        onSetReasoningEffort={(effort) => store.setReasoningEffort(effort)}
        onSetPermissionMode={(mode) => store.setPermissionMode(mode)}
        onInterruptDecision={(decs) => void store.submitInterruptDecisions(decs)}
        onAskUserSubmit={(reqId, ans, cust, cancelled) =>
          void store.answerAskUser(reqId, ans, cust, cancelled)}
      />
    </footer>
  </div>
</div>

<!-- Mobile Sessions Navigation Drawer (native modal <dialog>) -->
<dialog
  bind:this={mobileDrawerEl}
  class="drawer-dialog"
  closedby="any"
  aria-label="Sessions drawer"
  onclose={() => {
    if (mobileDrawerEl) mobileDrawerEl.returnValue = '';
  }}
>
  <SidebarRail
    idPrefix="mobile"
    sessions={store.sessions}
    activeThreadId={store.threadId}
    isRunning={store.isRunning}
    loading={store.sessionsLoading}
    disabled={store.isRunning}
    workspaceName={store.workspaceName}
    gitBranch={store.gitBranch}
    agentName={store.agentName}
    authRequired={store.authRequired}
    {connectionState}
    onNew={() => {
      store.newSession();
      closeMobileDrawer();
      composerRef?.focusInput();
    }}
    onSelect={(id) => {
      void store.openSession(id);
      closeMobileDrawer();
    }}
    onDelete={(id) => void store.removeSession(id)}
    onSearch={(q) => void store.refreshSessions(q)}
    onOpenSettings={() => {
      closeMobileDrawer();
      settingsDialogOpen = true;
    }}
    onClose={closeMobileDrawer}
  />
</dialog>

<CommandPalette
  open={paletteOpen}
  sessions={store.sessions}
  models={store.models}
  activeModel={store.modelLabel}
  activeModelDisplayName={store.modelDisplayName}
  reasoningEffort={store.reasoningEffort}
  permissionMode={store.permissionMode}
  commands={store.commands}
  sidebarCollapsed={store.sidebarCollapsed}
  {allWorkExpanded}
  {hasMessages}
  isRunning={store.isRunning}
  onClose={() => {
    paletteOpen = false;
  }}
  onNewSession={() => {
    store.newSession();
    composerRef?.focusInput();
  }}
  onForkSession={() => void store.createFork()}
  onSelectSession={(id) => void store.openSession(id)}
  onSelectModel={(ref) => void store.selectModel(ref)}
  onSetReasoningEffort={(effort) => void store.setReasoningEffort(effort)}
  onSetPermissionMode={(mode) => void store.setPermissionMode(mode)}
  onRunCommand={(cmd) => handleSubmitPrompt(cmd)}
  onToggleSidebar={() => store.toggleSidebar()}
  onToggleAllWork={toggleAllWork}
  onSetTheme={(t) => store.setTheme(t)}
  onSetPreset={(p) => store.setPreset(p)}
  onOpenSettings={() => {
    settingsDialogOpen = true;
  }}
  onOpenModelDialog={openModelPicker}
/>

<ModelDialog
  open={modelDialogOpen}
  activeModel={store.modelLabel}
  models={store.models}
  loading={store.modelsLoading}
  onClose={() => {
    modelDialogOpen = false;
  }}
  onSelect={(ref) => store.selectModel(ref)}
/>

<SettingsDialog
  open={settingsDialogOpen}
  authToken={store.authToken}
  authRequired={store.authRequired}
  theme={store.theme}
  preset={store.preset}
  permissionMode={store.permissionMode}
  plugins={store.plugins}
  onClose={() => {
    settingsDialogOpen = false;
  }}
  onSaveToken={(token) => {
    store.setAuthToken(token);
    void store.connect();
  }}
  onThemeChange={(choice) => store.setTheme(choice)}
  onPresetChange={(choice) => store.setPreset(choice)}
  onReloadPlugins={() => void store.submitInput('/reload')}
/>

{#if store.toast}
  <div class="toast-banner" data-tone={store.toast.tone} role="status" aria-live="polite">
    <Icon
      name={store.toast.tone === 'error'
        ? 'circle-x'
        : store.toast.tone === 'warning'
          ? 'triangle-alert'
          : 'info'}
      size={14}
    />
    <span>{store.toast.text}</span>
    <button
      type="button"
      class="icon-btn toast-close"
      onclick={() => store.dismissToast()}
      aria-label="Dismiss notification"
    >
      <Icon name="x" size={13} />
    </button>
  </div>
{/if}

<div class="visually-hidden" aria-live="polite" aria-atomic="true">
  {store.liveAnnouncement}
</div>

<style>
  .status-banner {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--sp-3);
    padding: var(--sp-3) var(--sp-4);
    border-radius: var(--r-lg);
    background: var(--error-surface);
  }

  .status-banner-icon {
    display: grid;
    place-items: center;
    color: var(--err-text);
  }

  .status-banner-copy {
    flex: 1;
    min-inline-size: 12rem;
  }

  .status-banner-copy h2 {
    font-size: var(--text-sm);
    color: var(--err-text);
  }

  .status-banner-copy p {
    margin: 2px 0 0;
    font-size: var(--text-xs);
    color: var(--text);
  }

  .status-banner-actions {
    display: flex;
    gap: var(--sp-2);
  }

  .welcome-stage {
    padding-block: clamp(1.5rem, 8vh, 4.5rem) var(--sp-4);
    display: flex;
    flex-direction: column;
    gap: var(--sp-5);
  }

  .welcome-copy h2 {
    font-size: var(--text-xl);
    font-weight: 600;
    color: var(--text);
  }

  .welcome-copy p {
    margin: var(--sp-1h) 0 0;
    font-size: var(--text-sm);
    color: var(--text-muted);
  }

  .welcome-model {
    font-weight: 500;
    color: var(--text);
  }

  .welcome-copy code {
    font-family: var(--font-mono);
    font-size: 0.9em;
    color: var(--text);
  }

  .starter-list {
    display: flex;
    flex-direction: column;
    gap: 2px;
    border-block-start: 1px solid var(--border-faint);
    padding-block-start: var(--sp-2);
  }

  .starter-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-3);
    min-block-size: max(2.4rem, var(--target-size));
    padding: var(--sp-2) var(--sp-3);
    margin-inline: calc(-1 * var(--sp-3));
    border: 0;
    border-radius: var(--r-md);
    background: transparent;
    color: var(--text-muted);
    font-size: var(--text-sm);
    text-align: start;
    cursor: pointer;
    transition:
      background-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  .starter-row:hover:not(:disabled) {
    background: var(--wash-hover);
    color: var(--text);
  }

  .starter-enter {
    display: grid;
    place-items: center;
    color: var(--icon-muted);
    opacity: 0;
    transition: opacity var(--dur-1) var(--ease-out);
  }

  .starter-row:is(:hover, :focus-visible) .starter-enter {
    opacity: 1;
  }

  .mcp-app-card {
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface);
    overflow: clip;
  }

  .mcp-app-header {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    min-block-size: 2.25rem;
    padding-inline: var(--sp-3);
    border-block-end: 1px solid var(--border-faint);
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .mcp-app-body {
    padding: var(--sp-3);
  }

  .notice-row {
    display: flex;
    align-items: flex-start;
    gap: var(--sp-2);
    padding: var(--sp-2) var(--sp-3);
    border-radius: var(--r-md);
    background: var(--accent-surface);
    color: var(--text);
    font-size: var(--text-sm);
  }

  .notice-row[data-level='warning'] {
    background: var(--warning-surface);
  }

  .notice-row[data-level='error'] {
    background: var(--error-surface);
  }

  .notice-icon {
    display: grid;
    place-items: center;
    margin-block-start: 2px;
    color: var(--accent-text);
  }

  .notice-icon[data-level='warning'] {
    color: var(--warn-text);
  }

  .notice-icon[data-level='error'] {
    color: var(--err-text);
  }

  .working-tail {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-2);
    padding-block: var(--sp-1);
    font-size: var(--text-sm);
    color: var(--text-muted);
  }

  .working-spinner {
    display: grid;
    place-items: center;
    color: var(--accent);
  }

  .working-elapsed {
    font-size: var(--text-xs);
    color: var(--text-faint);
  }

  .jump-latest-btn {
    position: absolute;
    inset-inline-start: 50%;
    inset-block-end: calc(7.5rem + env(safe-area-inset-bottom, 0px));
    translate: -50% 0;
    z-index: 8;
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1h);
    block-size: var(--h-control-sm);
    padding-inline: var(--sp-3);
    border-radius: var(--r-full);
    border: 1px solid var(--border);
    background: var(--surface-overlay);
    color: var(--text);
    font-size: var(--text-xs);
    font-weight: 500;
    box-shadow: var(--shadow-pop);
    cursor: pointer;
  }

  .jump-latest-btn:hover {
    background: var(--wash-hover);
  }

  .toast-banner {
    position: fixed;
    inset-inline-end: max(var(--sp-4), env(safe-area-inset-right, 0px));
    inset-block-end: max(var(--sp-4), env(safe-area-inset-bottom, 0px));
    z-index: 40;
    display: inline-flex;
    align-items: center;
    gap: var(--sp-2);
    max-inline-size: min(24rem, calc(100vw - 2rem));
    padding: var(--sp-2) var(--sp-2) var(--sp-2) var(--sp-3);
    border-radius: var(--r-lg);
    border: 1px solid var(--border);
    background: var(--surface-overlay);
    color: var(--text);
    font-size: var(--text-xs);
    box-shadow: var(--shadow-pop);
  }

  .toast-banner[data-tone='warning'] {
    border-color: color-mix(in oklab, var(--warn) 45%, var(--border));
    color: var(--warn-text);
  }

  .toast-banner[data-tone='error'] {
    border-color: color-mix(in oklab, var(--err) 45%, var(--border));
    color: var(--err-text);
  }

  .toast-close {
    flex-shrink: 0;
  }
</style>
