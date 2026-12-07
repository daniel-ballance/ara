<script lang="ts">
  import CollapsedProjectRail from './components/CollapsedProjectRail.svelte';
  import ShellCanvasStage from './components/ShellCanvasStage.svelte';
  import ShellNotifications from './components/ShellNotifications.svelte';
  import ShellOverlays from './components/ShellOverlays.svelte';
  import ShellSidebar from './components/ShellSidebar.svelte';
  import { createShellEvents, type ShellOverlayState } from './lib/shellEvents';
  import TranscriptPane from './components/TranscriptPane.svelte';
  import { createTranscriptScroll } from './lib/transcriptScroll.svelte';
  import { watchVisualViewport } from './lib/visualViewport';
  import { watchThemeColor } from './lib/themeDocument';
  import { onMount, tick } from 'svelte';
  import ChatHeader from './components/ChatHeader.svelte';
  import ComposerHost from './components/ComposerHost.svelte';
  import Icon from './components/Icon.svelte';
  import LazyMount from './components/LazyMount.svelte';
  import { lazyCanvasAppShell, lazyFilesDrawer, lazyProjectContextDrawer } from './lib/lazyComponents';
  import { createTimelineView } from './lib/timelineView.svelte';
  import ThreadStatusLine from './components/ThreadStatusLine.svelte';
  import SplitDivider from './components/SplitDivider.svelte';
  import { store } from './lib/state.svelte';
  import { canTriage, isSettled } from './lib/threadLifecycle';
  import type { UserAttachmentPreview, UserContentPart } from './lib/types';

  const overlays = $state<ShellOverlayState>({
    modelDialogOpen: false, settingsDialogOpen: false, addProjectDialogOpen: false, paletteOpen: false, botsDialogOpen: false,
  });
  let mobileDrawerEl: HTMLDialogElement | undefined = $state();
  let workspaceBodyEl: HTMLElement | undefined = $state();
  let bootstrapping = $state(true);
  let hydrateTimedOut = $state(false);
  const timeline = createTimelineView(store);
  // A thread with content counts as hydrating until the lazy row-grouping chunk lands.
  const rawHydrating = $derived(
    bootstrapping || timeline.pending || (store.activeThread.hydrating && !store.activeThread.hydrated),
  );
  const hideWhileHydrating = $derived(rawHydrating && !hydrateTimedOut);
  // Cold-load reveal (zero CLS): /health- and thread-driven chrome stays invisible via CSS on
  // `data-booting` until the first hydrated frame, then appears in its final position; layout
  // transitions switch on two frames later so later landing/conversation moves still animate.
  let revealed = $state(false);
  let motionReady = $state(false);
  $effect(() => {
    if (hideWhileHydrating || motionReady) return;
    revealed = true;
    let raf = requestAnimationFrame(() => {
      raf = requestAnimationFrame(() => (motionReady = true));
    });
    return () => cancelAnimationFrame(raf);
  });
  let timelineEl: HTMLElement | undefined = $state();
  let transcriptInnerEl: HTMLElement | undefined = $state();
  let composerRef: ComposerHost | undefined = $state();

  // Dynamic Canvas responsive geometry (`>= 58rem` / 928px enables side-by-side split)
  let workspaceBodyWidth = $state(1280);
  const stageMode = $derived<'split' | 'tabs'>(workspaceBodyWidth >= 928 ? 'split' : 'tabs');
  const stageHasTiles = $derived(store.canvasTiles.length > 0);
  const splitStageActive = $derived(stageMode === 'split' && store.stageOpen && stageHasTiles);
  const tabStageActive = $derived(stageMode === 'tabs' && store.stageMobileTab === 'canvas' && (stageHasTiles || store.stageOpen));
  const skipToCanvas = $derived(store.webLayout === 'canvas-first' && !store.copilotOpen);
  // Entering Canvas-first on a compact workspace (server/URL default or toggle): keep the modal
  // copilot sheet closed so it never immediately covers the Canvas.
  let lastWebLayout: string | null = null;
  $effect(() => {
    const layout = store.webLayout;
    if (layout === 'canvas-first' && lastWebLayout !== layout && stageMode === 'tabs') store.copilotOpen = false;
    lastWebLayout = layout;
  });

  // Smart follow-bottom scroll state owned strictly by .timeline-viewport
  let isFollowingBottom = $state(true);
  let workOverrides = $state<Record<string, boolean>>({});
  let allWorkExpanded = $state(false);

  // Elapsed timer for the single tail "Working…" indicator
  let elapsedMs = $state(0);

  // Full chat-pane drag-and-drop overlay state
  let isWorkspaceDragOver = $state(false);

  // Mobile visualViewport pinning for iOS virtual keyboard clearance
  let vvPinned = $state(false);
  let mobileKeyboardOpen = $state(false);
  let shellHeight = $state<string | null>(null);
  let shellTop = $state<string | null>(null);

  const timelineRows = $derived(timeline.rows);
  const cumulativeEdits = $derived(timeline.cumulativeEdits);
  const hasWorkGroups = $derived(timeline.hasWorkGroups);
  const hasMessages = $derived(store.items.length > 0);
  const turnMeta = $derived(timeline.turnMeta);
  let activeTurnId = $state<string | null>(null);
  const stagePinnedOpen = $derived(store.stageOpen && stageHasTiles);
  const activeTitle = $derived(store.activeSessionTitle || (store.activeProject?.is_scratch ? 'New chat' : 'New thread'));
  const isActiveScratch = $derived(Boolean(store.activeProject?.is_scratch));
  const isEmptyLanding = $derived(
    timelineRows.length === 0 &&
      store.connected &&
      !store.authRequired &&
      !store.isRunning &&
      !tabStageActive &&
      !splitStageActive &&
      store.pendingInterrupts.length === 0 &&
      !store.pendingAskUser &&
      !mobileKeyboardOpen &&
      !vvPinned &&
      !hideWhileHydrating,
  );
  let dismissedRecovery = $state('');
  $effect(() => {
    const scope = store.contextKey;
    const open = store.contextDrawerOpen;
    if (scope && store.projectMode === 'chat') {
      void store.refreshContext(!open);
    }
  });
  $effect(() => {
    if (isActiveScratch) void store.loadChatAgentChoices();
  });

  const connectionState = $derived(
    store.isRunning
      ? ('running' as const)
      : store.connected
        ? ('connected' as const)
        : store.connectionError
          ? ('error' as const)
          : ('idle' as const),
  );

  // Bound hydration hiding so a stalled server/worker never leaves the viewport blank indefinitely
  $effect(() => {
    if (!rawHydrating) {
      hydrateTimedOut = false;
      return;
    }
    const timer = window.setTimeout(() => {
      hydrateTimedOut = true;
    }, 1500);
    return () => window.clearTimeout(timer);
  });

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

  // Observe `.workspace-body` inline-size for split vs. tabs Canvas mode
  $effect(() => {
    const el = workspaceBodyEl;
    if (!el || typeof ResizeObserver === 'undefined') return;
    workspaceBodyWidth = el.clientWidth || window.innerWidth;
    const ro = new ResizeObserver((entries) => {
      for (const entry of entries) {
        workspaceBodyWidth = entry.contentRect.width;
      }
    });
    ro.observe(el);
    return () => ro.disconnect();
  });

  const activeSummary = $derived(store.sessionSummary(store.activeProjectId, store.threadId));
  const activeLive = $derived(store.getThreadStatus(store.activeProjectId, store.threadId));
  const activeSettled = $derived(
    activeSummary ? isSettled(activeSummary, activeLive, store.lifecycleNow, store.autoSettleDays) : false,
  );

  /** Settle the open thread, or bring it back if it is already settled (⌘⇧S). */
  function toggleSettleActiveThread() {
    if (!activeSummary || !canTriage(activeLive)) return;
    if (activeSettled) void store.unsettleThread(store.threadId, store.activeProjectId);
    else void store.settleThread(store.threadId, store.activeProjectId);
  }

  // The open thread counts as read while the page is visible and focused.
  $effect(() => {
    void store.sessionSummary(store.activeProjectId, store.threadId);
    void store.getThreadStatus(store.activeProjectId, store.threadId);
    void store.lifecycleNow;
    queueMicrotask(() => store.syncActiveThreadVisit());
  });

  $effect(() => {
    const stopClock = store.startLifecycleClock();
    const onAttention = () => store.syncActiveThreadVisit();
    window.addEventListener('focus', onAttention);
    document.addEventListener('visibilitychange', onAttention);
    return () => {
      stopClock();
      window.removeEventListener('focus', onAttention);
      document.removeEventListener('visibilitychange', onAttention);
    };
  });

  $effect(() => {
    void store.customizations.componentVersion;
    return watchThemeColor(
      store.theme,
      store.preset,
      store.customThemes.find((theme) => theme.id === store.preset),
    );
  });

  function isPersistentSidebarViewport(): boolean {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
    if (window.matchMedia('(min-width: 60rem)').matches) return true;
    return !stagePinnedOpen && window.matchMedia('(min-width: 56rem)').matches;
  }

  // Close the slide-over mobile drawer if Canvas closes on Duo landscape (56rem..60rem) and the desktop rail appears.
  $effect(() => {
    void stagePinnedOpen;
    if (isPersistentSidebarViewport()) closeMobileDrawer();
  });

  onMount(() => {
    store.applyThemeAttribute();
    void store.connect().finally(() => { bootstrapping = false; });

    // Coalesced visualViewport handling for touch keyboards (phones + iPads at any width).
    // Publishes --vv-height, --vv-top, data-keyboard-open, data-vv-pinned on <html> so top-layer
    // dialogs, sheets, drawers, and sibling components can share one source of truth.
    const desktop = window.matchMedia('(min-width: 60rem)');
    const duoDesktop = window.matchMedia('(min-width: 56rem)');
    const onLayoutChange = () => {
      if (isPersistentSidebarViewport()) closeMobileDrawer();
    };
    desktop.addEventListener('change', onLayoutChange);
    duoDesktop.addEventListener('change', onLayoutChange);
    const stopViewport = watchVisualViewport(
      () => workspaceBodyEl,
      (pinned, keyboard, height, top) => {
        vvPinned = pinned;
        mobileKeyboardOpen = keyboard;
        shellHeight = height;
        shellTop = top;
      },
      () => {
        if (isFollowingBottom && timelineEl && !hideWhileHydrating) {
          timelineEl.scrollTop = timelineEl.scrollHeight;
        }
      },
    );
    return () => {
      desktop.removeEventListener('change', onLayoutChange);
      duoDesktop.removeEventListener('change', onLayoutChange);
      stopViewport();
      store.disconnect();
    };
  });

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
    overlays.modelDialogOpen = true;
    void store.refreshModels();
  }

  function openPalette() {
    overlays.paletteOpen = true;
    if (store.models.length === 0 && store.connected) {
      void store.refreshModels();
    }
    if (store.connected) {
      void store.refreshCanvasTemplates();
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

  function handleSubmitPrompt(
    text: string,
    queueMode: 'steer' | 'followUp' = 'steer',
    contentParts?: UserContentPart[],
    attachments?: UserAttachmentPreview[],
  ) {
    isFollowingBottom = true;
    timeline.warmForSend();
    void store.sendPrompt(text, queueMode, contentParts, attachments);
  }

  function jumpToEditStep(stepId: string) {
    // Expand the work group containing `stepId` and scroll it into view.
    for (const row of timelineRows) {
      if (row.rowKind === 'work' && row.steps.some((s) => s.id === stepId)) {
        workOverrides = { ...workOverrides, [row.id]: true };
        break;
      }
    }
    void tick().then(() => {
      const target = document.querySelector(`[data-step-id="${CSS.escape(stepId)}"]`);
      target?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    });
  }

  function handleReusePrompt(text: string) {
    store.composerDraft = text;
    composerRef?.focusInput();
  }

  const { handleTimelineScroll, jumpToLatest, jumpToTurn, withScrollAnchorPreserved } = createTranscriptScroll({
    store,
    get timelineEl() { return timelineEl; },
    get transcriptInnerEl() { return transcriptInnerEl; },
    get hideWhileHydrating() { return hideWhileHydrating; },
    get turnMeta() { return turnMeta; },
    get isFollowingBottom() { return isFollowingBottom; },
    set isFollowingBottom(value) { isFollowingBottom = value; },
    set activeTurnId(value: string | null) { activeTurnId = value; },
  });

  const focusComposer = () => composerRef?.focusInput();
  const openAddProject = () => { overlays.addProjectDialogOpen = true; };
  const openSettings = () => { overlays.settingsDialogOpen = true; };
  const openBots = () => { overlays.botsDialogOpen = true; };

  const events = createShellEvents({
    store, overlays,
    getMobileDrawer: () => mobileDrawerEl,
    getComposer: () => composerRef,
    onWorkspaceDragChange: (active) => { isWorkspaceDragOver = active; },
    closeMobileDrawer, openMobileDrawer, openPalette, isPersistentSidebarViewport,
    openModelPicker, toggleSettleActiveThread, toggleAllWork,
    hasWorkGroups: () => hasWorkGroups,
  });
</script>

<svelte:window
  onkeydown={events.handleWindowKeydown}
  onpaste={events.handleWindowPaste}
  ondragover={events.handleWindowDragOver}
  ondrop={events.handleWindowDrop}
  ondragend={events.resetWorkspaceDrag}
  onblur={events.resetWorkspaceDrag}
/>

<a href="#main-content" class="skip-link">{skipToCanvas ? 'Skip to Canvas' : 'Skip to conversation'}</a>

<div
  class="app-shell"
  data-sidebar-collapsed={store.sidebarCollapsed}
  data-has-rail={store.sidebarCollapsed && store.projects.length > 1}
  data-stage-open={stagePinnedOpen ? 'true' : 'false'}
  data-booting={revealed ? undefined : 'true'}
  data-motion-ready={motionReady ? 'true' : undefined}
  data-vv-pinned={vvPinned}
  data-keyboard-open={mobileKeyboardOpen}
  style:--shell-height={shellHeight ?? undefined}
  style:--shell-top={shellTop ?? undefined}
>
  <CollapsedProjectRail {focusComposer} {openAddProject} />

  <aside
    class="desktop-sidebar"
    data-slot="sidebar"
    aria-label="Projects and threads"
    aria-hidden={store.sidebarCollapsed}
  >
    <ShellSidebar placement="desktop" {connectionState} {closeMobileDrawer} {focusComposer} {openAddProject} {openSettings} {openBots} />
  </aside>

  {#snippet appCanvasSlot()}
    <ShellCanvasStage stageRenderMode="app" {withScrollAnchorPreserved} />
  {/snippet}

  {#snippet conversationColumn()}
  <div
    class="workspace-column"
    role="region"
    aria-label="Conversation workspace"
    data-workspace-area="conversation"
    data-empty-landing={isEmptyLanding ? 'true' : undefined}
    data-drag-over={isWorkspaceDragOver}
    ondragenter={events.handleWorkspaceDragEnter}
    ondragover={events.handleWorkspaceDragOver}
    ondragleave={events.handleWorkspaceDragLeave}
    ondrop={events.handleWorkspaceDrop}
  >
    {#if isWorkspaceDragOver}
      <div class="workspace-drop-overlay" aria-hidden="true">
        <div class="workspace-drop-pill">
          <Icon name="paperclip" size={18} />
          <span>Drop files or screenshots to attach</span>
        </div>
      </div>
    {/if}
    <ChatHeader
      title={activeTitle}
      workspaceName={store.workspaceName}
      workspaceColor={store.activeProject?.color ?? null}
      isScratch={isActiveScratch}
      projectMode={store.projectMode}
      agentName={(isActiveScratch ? store.chatAgent : activeSummary?.agent_name ?? store.activeProject?.agent) ?? undefined}
      contextOpen={store.contextDrawerOpen}
      contextCount={(store.contextSnapshot?.uploads.length ?? 0) + (store.contextSnapshot?.artifacts.length ?? 0)}
      onToggleContext={() => {
        store.filesDrawerOpen = false;
        store.contextDrawerOpen = !store.contextDrawerOpen;
      }}
      gitBranch={store.gitBranch}
      worktreePath={store.activeWorktreePath}
      sidebarCollapsed={store.sidebarCollapsed}
      attentionCount={store.drawerActivity.attention}
      unreadCount={store.drawerActivity.unread}
      runningCount={store.drawerActivity.running}
      changedFileCount={timeline.changedFileCount}
      filesDrawerOpen={store.filesDrawerOpen}
      canvasTileCount={store.canvasTiles.length}
      canvasUnreadCount={store.canvasUnreadCount}
      stageOpen={store.stageOpen}
      {stageMode}
      stageMobileTab={store.stageMobileTab}
      {hasMessages}
      {hasWorkGroups}
      {allWorkExpanded}
      isRunning={store.isRunning}
      authRequired={store.authRequired}
      {connectionState}
      onOpenMobileDrawer={openMobileDrawer}
      onToggleDesktopSidebar={() => store.toggleSidebar()}
      onOpenPalette={openPalette}
      onFork={() => void store.forkActiveSession()}
      onToggleFilesDrawer={() => {
        store.toggleFilesDrawer();
      }}
      onToggleStage={() => withScrollAnchorPreserved(() => store.toggleStage())}
      onSelectStageTab={(tab) => store.setStageMobileTab(tab)}
      onIsolateWorktree={() => void store.isolateActiveThreadWorktree()}
      onToggleAllWork={toggleAllWork}
      onOpenSettings={openSettings}
    />

    <TranscriptPane
      {store} bind:timelineEl bind:transcriptInnerEl
      {tabStageActive} {hideWhileHydrating} {timelineRows} {turnMeta} {activeTurnId}
      {activeSummary} {isActiveScratch} {elapsedMs} {workOverrides} {isFollowingBottom}
      {mobileKeyboardOpen} {vvPinned} {handleTimelineScroll} {handleSubmitPrompt}
      {handleReusePrompt} {handleWorkOverride} {withScrollAnchorPreserved}
      {jumpToTurn} {jumpToLatest} onSignIn={() => { overlays.settingsDialogOpen = true; }}
    />

    {#if store.webLayout !== 'canvas-first' && stageMode === 'tabs' && (stageHasTiles || store.stageOpen)}
      <div class="stage-tab-slot" hidden={!tabStageActive}>
        <ShellCanvasStage stageRenderMode="tabs" {withScrollAnchorPreserved} />
      </div>
    {/if}

    <footer class="composer-dock" class:hydrating={hideWhileHydrating}>
      {#if activeSummary?.recovery_notice && dismissedRecovery !== `${store.threadId}:${activeSummary.updated_at}`}
        <div class="recovery-banner" role="status">
          <span>{activeSummary.recovery_notice}</span>
          <button type="button" class="icon-btn" aria-label="Dismiss recovery notice"
            onclick={() => { dismissedRecovery = `${store.threadId}:${activeSummary?.updated_at}`; }}>
            <Icon name="x" size={14} />
          </button>
        </div>
      {/if}
      {#if isActiveScratch && !hasMessages && !store.isRunning && !(activeSummary?.message_count)}
        <label class="chat-agent-picker">
          Agent
          <select value={store.chatAgent} onchange={(event) => store.selectChatAgent(event.currentTarget.value)}>
            {#each store.chatAgentChoices as agent (agent.name)}
              <option value={agent.name}>{agent.name}</option>
            {/each}
          </select>
        </label>
      {/if}
      <ThreadStatusLine
        summary={activeSummary}
        live={activeLive}
        now={store.lifecycleNow}
        settled={activeSettled}
        onWake={() => void store.wakeThread(store.threadId, store.activeProjectId)}
        onUnsettle={() => void store.unsettleThread(store.threadId, store.activeProjectId)}
        onDismissWoke={() => void store.markThreadVisited(store.threadId, store.activeProjectId)}
      />
      <ComposerHost
        bind:this={composerRef}
        draft={store.composerDraft}
        isRunning={store.isRunning}
        connected={store.connected && !store.authRequired}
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
        submittingRequestId={store.activeThread.submittingRequestId}
        queue={store.activeQueue}
        onDraftChange={(next) => {
          store.composerDraft = next;
        }}
        onSubmit={handleSubmitPrompt}
        onNotify={(msg, tone) => store.showToast(msg, tone)}
        onCancel={() => void store.cancelActiveRun()}
        onOpenModelPicker={openModelPicker}
        onSetReasoningEffort={(effort) => store.selectReasoningEffort(effort)}
        onCycleReasoningEffort={() => void store.cycleReasoningEffort()}
        onSetPermissionMode={(mode) => store.selectPermissionMode(mode)}
        onEditQueueItem={(entryId, text, kind) => void store.editQueueItem(entryId, text, kind)}
        onRemoveQueueItem={(entryId) => void store.removeQueueItem(entryId)}
        onWithdrawLastQueueItem={() => void store.withdrawLastQueueItem()}
        onInterruptDecision={(decs) => void store.resolveInterrupts(decs)}
        onAskUserSubmit={(reqId, ans, cust, cancelled) =>
          void store.submitAskUser(ans, cust, cancelled, reqId)}
      />
    </footer>
  </div>
  {/snippet}

  <div
    bind:this={workspaceBodyEl}
    class="workspace-body"
    data-stage-open={splitStageActive}
    data-stage-mode={stageMode}
    data-web-layout={store.webLayout}
    style:--stage-width={`${Math.round(store.stageSplitRatio * 1000) / 10}%`}
  >
    {#if store.webLayout === 'canvas-first'}
      <LazyMount component={lazyCanvasAppShell}>
        {#snippet children(CanvasAppShell)}
          <CanvasAppShell
            copilotOpen={store.copilotOpen}
            compactViewport={stageMode === 'tabs'}
            onCloseCopilot={() => {
              store.copilotOpen = false;
            }}
            canvas={appCanvasSlot}
            copilot={conversationColumn}
          />
        {/snippet}
      </LazyMount>
    {:else}
      {#if splitStageActive}
        <div class="stage-split-slot">
          <ShellCanvasStage stageRenderMode="split" {withScrollAnchorPreserved} />
        </div>
        <SplitDivider
          ratio={store.stageSplitRatio}
          containerEl={workspaceBodyEl}
          onChangeRatio={(next, persist = true) => store.setStageSplitRatio(next, persist)}
        />
      {/if}
      {@render conversationColumn()}
    {/if}

  {#if store.contextDrawerOpen && store.projectMode === 'chat'}
    {#key store.contextKey}
      <LazyMount component={lazyProjectContextDrawer}>
        {#snippet children(ProjectContextDrawer)}
          <ProjectContextDrawer
            opts={store.contextRequestOptions}
            threadId={store.contextThreadId}
            snapshot={store.contextSnapshot}
            loading={store.contextLoading}
            loadError={store.contextError}
            onRefresh={() => store.refreshContext()}
            onClose={() => { store.contextDrawerOpen = false; }}
          />
        {/snippet}
      </LazyMount>
    {/key}
  {/if}
  <LazyMount component={lazyFilesDrawer} when={store.filesDrawerOpen}>
    {#snippet children(FilesDrawer)}
      <FilesDrawer
        open={store.filesDrawerOpen}
        overlay={splitStageActive}
        edits={cumulativeEdits}
        branch={store.gitBranch}
        worktreePath={store.activeWorktreePath}
        onClose={() => {
          store.filesDrawerOpen = false;
        }}
        onSelectStep={jumpToEditStep}
      />
    {/snippet}
  </LazyMount>
  </div>
</div>

<ShellOverlays
  {overlays} bind:mobileDrawerEl {allWorkExpanded} {hasMessages} {activeSettled}
  canSettleThread={Boolean(activeSummary) && canTriage(activeLive)}
  {focusComposer} {openModelPicker} {handleSubmitPrompt} {toggleAllWork} {toggleSettleActiveThread}
>
  {#snippet sidebar()}
    <ShellSidebar placement="mobile" {connectionState} {closeMobileDrawer} {focusComposer} {openAddProject} {openSettings} {openBots} />
  {/snippet}
</ShellOverlays>
<ShellNotifications />

<style>
  .workspace-drop-overlay {
    position: absolute;
    inset: var(--sp-3);
    z-index: 30;
    pointer-events: none;
    display: grid;
    place-items: center;
    border-radius: var(--r-2xl);
    border: 2px dashed var(--ring);
    background: color-mix(in oklab, var(--surface-overlay) 78%, transparent);
    backdrop-filter: blur(3px);
  }

  .workspace-drop-pill {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-2);
    padding: var(--sp-2h) var(--sp-4);
    border-radius: var(--r-full);
    background: var(--surface-raised);
    border: 1px solid var(--border);
    box-shadow: var(--shadow-pop);
    color: var(--text);
    font-size: var(--text-sm);
    font-weight: 500;
  }

  .composer-dock { position: relative; }
  .recovery-banner, .chat-agent-picker {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    margin: var(--sp-1h) auto;
    padding-inline: var(--sp-3);
    max-inline-size: var(--readable-max, var(--content-max));
    font-size: var(--text-sm);
  }
  .workspace-column[data-empty-landing='true'] .chat-agent-picker {
    justify-content: center;
  }
  .recovery-banner { justify-content: space-between; background: var(--surface-raised); }
  .chat-agent-picker select {
    color: var(--text);
    background: var(--surface-raised);
    border: 1px solid var(--border);
    border-radius: var(--r-full);
    padding-inline: var(--sp-2);
    min-block-size: var(--target-size);
  }

</style>
