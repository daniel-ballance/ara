<script lang="ts">
  import { onMount, tick } from 'svelte';
  import A2UISurface from './components/A2UISurface.svelte';
  import AddProjectDialog from './components/AddProjectDialog.svelte';
  import CanvasStage from './components/CanvasStage.svelte';
  import ChatHeader from './components/ChatHeader.svelte';
  import CommandPalette from './components/CommandPalette.svelte';
  import ComposerHost from './components/ComposerHost.svelte';
  import FilesDrawer from './components/FilesDrawer.svelte';
  import Icon from './components/Icon.svelte';
  import { recordRender, renderStart } from './lib/client-perf';
  import MessageRow from './components/MessageRow.svelte';
  import ModelDialog from './components/ModelDialog.svelte';
  import SettingsDialog from './components/SettingsDialog.svelte';
  import SidebarRail from './components/SidebarRail.svelte';
  import SplitDivider from './components/SplitDivider.svelte';
  import WorkGroup from './components/WorkGroup.svelte';
  import { formatPrettyModel } from './lib/format';
  import { surfaceRecordToA2UIState } from './lib/a2ui';
  import { SCRATCH_PROJECT_ID, store } from './lib/state.svelte';
  import {
    attachBackdropLightDismiss,
    formatDuration,
    groupTimelineRows,
    makeMonogram,
    type EditIndexEntry,
  } from './lib/timeline';
  import type { UserAttachmentPreview, UserContentPart } from './lib/types';

  let modelDialogOpen = $state(false);
  let settingsDialogOpen = $state(false);
  let addProjectDialogOpen = $state(false);
  let paletteOpen = $state(false);
  let mobileDrawerEl: HTMLDialogElement | undefined = $state();
  let workspaceBodyEl: HTMLElement | undefined = $state();
  let bootstrapping = $state(true);
  let hydrateTimedOut = $state(false);
  const rawHydrating = $derived(
    bootstrapping || (store.activeThread.hydrating && !store.activeThread.hydrated),
  );
  const hideWhileHydrating = $derived(rawHydrating && !hydrateTimedOut);
  let timelineEl: HTMLElement | undefined = $state();
  let composerRef: ComposerHost | undefined = $state();

  // Dynamic Canvas responsive geometry (`>= 58rem` / 928px enables side-by-side split)
  let workspaceBodyWidth = $state(1280);
  const stageMode = $derived<'split' | 'tabs'>(workspaceBodyWidth >= 928 ? 'split' : 'tabs');
  const stageHasTiles = $derived(store.canvasTiles.length > 0);
  const splitStageActive = $derived(stageMode === 'split' && store.stageOpen && stageHasTiles);
  const tabStageActive = $derived(stageMode === 'tabs' && store.stageMobileTab === 'canvas' && (stageHasTiles || store.stageOpen));

  // Smart follow-bottom scroll state owned strictly by .timeline-viewport
  let isFollowingBottom = $state(true);
  let workOverrides = $state<Record<string, boolean>>({});
  let allWorkExpanded = $state(false);

  // Elapsed timer for the single tail "Working…" indicator
  let elapsedMs = $state(0);

  // Full chat-pane drag-and-drop overlay state
  let isWorkspaceDragOver = $state(false);
  let workspaceDragDepth = 0;

  // Mobile visualViewport pinning for iOS virtual keyboard clearance
  let vvPinned = $state(false);
  let mobileKeyboardOpen = $state(false);
  let shellHeight = $state<string | null>(null);
  let shellTop = $state<string | null>(null);

  const STARTER_PROMPTS = [
    'Summarize the repository layout and key entry points.',
    'Run the test suite and report any failures.',
    'Show me a live A2UI status card of this workspace.',
  ];

  const timelineRows = $derived.by(() => {
    const start = renderStart();
    const rows = groupTimelineRows(store.items, store.isRunning, store.surfacesById);
    recordRender('timeline', start);
    return rows;
  });
  const cumulativeEdits = $derived.by((): EditIndexEntry[] => {
    const out: EditIndexEntry[] = [];
    for (const row of timelineRows) {
      if (row.rowKind === 'work' && row.edits.length > 0) {
        out.push(...row.edits);
      }
    }
    return out;
  });
  const changedFileCount = $derived.by(() => new Set(cumulativeEdits.map((e) => e.path)).size);
  const hasWorkGroups = $derived(timelineRows.some((r) => r.rowKind === 'work'));
  const hasMessages = $derived(store.items.length > 0);
  const activeTitle = $derived(store.activeSessionTitle || 'New thread');
  const isActiveScratch = $derived(Boolean(store.activeProject?.is_scratch));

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

  // Preserve top-visible transcript row offset when Canvas split opens/closes for scrolled-up readers
  function withScrollAnchorPreserved(fn: () => void) {
    const el = timelineEl;
    if (!el || isFollowingBottom) {
      fn();
      return;
    }
    const rows = el.querySelectorAll<HTMLElement>('[data-row-id]');
    let anchorId: string | null = null;
    let anchorOffset = 0;
    for (const rowEl of rows) {
      const top = rowEl.offsetTop - el.scrollTop;
      if (top + rowEl.offsetHeight >= 0) {
        anchorId = rowEl.dataset.rowId ?? null;
        anchorOffset = top;
        break;
      }
    }
    fn();
    if (anchorId) {
      void tick().then(() => {
        if (!timelineEl || isFollowingBottom) return;
        const target = timelineEl.querySelector<HTMLElement>(
          `[data-row-id="${CSS.escape(anchorId!)}"]`,
        );
        if (target) {
          timelineEl.scrollTop = Math.max(0, target.offsetTop - anchorOffset);
        }
      });
    }
  }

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
    void store.connect().finally(() => { bootstrapping = false; });

    // Coalesced visualViewport handling for iOS virtual keyboard when an input is focused
    const desktop = window.matchMedia('(min-width: 60rem)');
    const onLayoutChange = () => {
      if (desktop.matches) closeMobileDrawer();
    };
    desktop.addEventListener('change', onLayoutChange);
    const vv = window.visualViewport;
    let vvRaf: number | null = null;

    const isEditableFocused = () => {
      const el = document.activeElement;
      if (!el) return false;
      const tag = el.tagName;
      return tag === 'TEXTAREA' || tag === 'INPUT' || (el as HTMLElement).isContentEditable;
    };

    const isComposerFocused = () => document.activeElement?.id === 'ara-prompt-input';

    const syncViewport = () => {
      vvRaf = null;
      const mobile = !desktop.matches;
      const editable = isEditableFocused();
      if (!vv) {
        vvPinned = false;
        mobileKeyboardOpen = mobile && isComposerFocused() && window.innerHeight < 540;
        shellHeight = null;
        shellTop = null;
        return;
      }
      const unzoomed = Math.abs(vv.scale - 1) < 0.05;
      const keyboardOpen = vv.height < window.innerHeight - 80;
      mobileKeyboardOpen = mobile && isComposerFocused() && (keyboardOpen || vv.height < 540);
      if (mobile && unzoomed && editable && keyboardOpen) {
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
      desktop.removeEventListener('change', onLayoutChange);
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

  function handleSubmitPrompt(
    text: string,
    queueMode: 'steer' | 'followUp' = 'steer',
    contentParts?: UserContentPart[],
    attachments?: UserAttachmentPreview[],
  ) {
    isFollowingBottom = true;
    void store.submitInput(text, queueMode, contentParts, attachments);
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

  let lastEscAt = 0;

  function handleWindowKeydown(event: KeyboardEvent) {
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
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

    // Ignore unmodified keys (Escape cancel, `/` focus) while any modal is open, including
    // AddProjectDialog and A2UI `Modal`; Ctrl+K / Ctrl+B above must still close their dialogs.
    const anyModalOpen =
      paletteOpen || modelDialogOpen || settingsDialogOpen || Boolean(document.querySelector('dialog[open]'));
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

  function hasFileTransfer(event: DragEvent): boolean {
    return Boolean(
      event.dataTransfer?.types && Array.from(event.dataTransfer.types).includes('Files'),
    );
  }

  function resetWorkspaceDrag() {
    workspaceDragDepth = 0;
    isWorkspaceDragOver = false;
  }

  function handleWorkspaceDragEnter(event: DragEvent) {
    if (!store.connected || !hasFileTransfer(event)) return;
    event.preventDefault();
    workspaceDragDepth += 1;
    isWorkspaceDragOver = true;
  }

  function handleWorkspaceDragOver(event: DragEvent) {
    if (!store.connected || !hasFileTransfer(event)) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
    isWorkspaceDragOver = true;
  }

  function handleWorkspaceDragLeave(event: DragEvent) {
    if (!isWorkspaceDragOver) return;
    workspaceDragDepth = Math.max(0, workspaceDragDepth - 1);
    const container = event.currentTarget as HTMLElement | null;
    if (workspaceDragDepth === 0 || !container?.contains(event.relatedTarget as Node | null)) {
      resetWorkspaceDrag();
    }
  }

  function handleWorkspaceDrop(event: DragEvent) {
    resetWorkspaceDrag();
    if (!store.connected || event.defaultPrevented) return;
    if (event.dataTransfer?.files && event.dataTransfer.files.length > 0) {
      event.preventDefault();
      composerRef?.addFiles(event.dataTransfer.files);
    }
  }

  function handleWindowDragOver(event: DragEvent) {
    if (hasFileTransfer(event)) {
      event.preventDefault();
    }
  }

  function handleWindowDrop(event: DragEvent) {
    resetWorkspaceDrag();
    if (hasFileTransfer(event)) {
      event.preventDefault();
    }
  }

  function handleWindowPaste(event: ClipboardEvent) {
    if (!store.connected || document.querySelector("dialog[open]")) return;
    const anyModalOpen =
      paletteOpen ||
      modelDialogOpen ||
      settingsDialogOpen ||
      addProjectDialogOpen ||
      Boolean(mobileDrawerEl?.open);
    if (anyModalOpen) return;

    const target = event.target;
    if (
      target instanceof HTMLInputElement ||
      target instanceof HTMLTextAreaElement ||
      (target instanceof HTMLElement && target.isContentEditable)
    ) {
      return;
    }
    composerRef?.handleExternalPaste(event);
  }
</script>

<svelte:window
  onkeydown={handleWindowKeydown}
  onpaste={handleWindowPaste}
  ondragover={handleWindowDragOver}
  ondrop={handleWindowDrop}
  ondragend={resetWorkspaceDrag}
  onblur={resetWorkspaceDrag}
/>

<a href="#main-content" class="skip-link">Skip to conversation</a>

<div
  class="app-shell"
  data-sidebar-collapsed={store.sidebarCollapsed}
  data-has-rail={store.sidebarCollapsed && store.projects.length > 1}
  data-vv-pinned={vvPinned}
  data-keyboard-open={mobileKeyboardOpen}
  style:--shell-height={shellHeight ?? undefined}
  style:--shell-top={shellTop ?? undefined}
>
  {#if store.sidebarCollapsed && store.projects.length > 1}
    <nav class="collapsed-project-rail desktop-only" aria-label="Projects">
      <button
        type="button"
        class="rail-pill"
        onclick={() => {
          void store.startQuickWork();
          composerRef?.focusInput();
        }}
        title="Quick work (Scratch)"
        aria-label="Quick work in Scratch"
      >
        <Icon name="sparkles" size={14} />
      </button>
      <span class="rail-divider" aria-hidden="true"></span>
      {#each store.projects.filter((p) => !p.is_scratch && p.id !== SCRATCH_PROJECT_ID) as proj (proj.id)}
        {@const active = proj.id === store.activeProjectId}
        <button
          type="button"
          class="rail-pill"
          data-active={active}
          onclick={() => {
            void store.startNewThreadInProject(proj.id);
          }}
          title={proj.name}
          aria-label="{makeMonogram(proj.name)} Switch to {proj.name}"
        >
          <span>{makeMonogram(proj.name)}</span>
        </button>
      {/each}
      {#if store.hubEnabled}
        <button
          type="button"
          class="rail-pill muted"
          onclick={() => {
            addProjectDialogOpen = true;
          }}
          title="Add project"
          aria-label="Add project workspace"
        >
          <Icon name="plus" size={14} />
        </button>
      {/if}
    </nav>
  {/if}

  <aside
    class="desktop-sidebar"
    data-slot="sidebar"
    aria-label="Projects and threads"
    aria-hidden={store.sidebarCollapsed}
  >
    <SidebarRail
      idPrefix="desktop"
      projects={store.projects}
      hubEnabled={store.hubEnabled}
      activeProjectId={store.activeProjectId}
      activeThreadId={store.threadId}
      projectSessions={store.projectSessions}
      collapsedProjects={store.collapsedProjects}
      showArchived={store.showArchived}
      loading={store.sessionsLoading}
      authRequired={store.authRequired}
      {connectionState}
      getThreadStatus={(pid, tid) => store.getThreadStatus(pid, tid)}
      isThreadUnread={(pid, tid) => store.isThreadUnread(pid, tid)}
      onQuickWork={() => {
        void store.startQuickWork();
        composerRef?.focusInput();
      }}
      onNewThreadInProject={(pid) => {
        void store.startNewThreadInProject(pid);
        composerRef?.focusInput();
      }}
      onSelectThread={(pid, sid) => void store.openSession(sid, pid)}
      onRenameSession={(pid, sid, title) => void store.renameSession(sid, title, pid)}
      onTogglePin={(pid, sid) => void store.togglePinSession(sid, pid)}
      onToggleArchive={(pid, sid) => void store.toggleArchiveSession(sid, pid)}
      onDeleteSession={(pid, sid) => void store.removeSession(sid, pid)}
      onToggleProject={(pid) => store.toggleProjectExpanded(pid)}
      onAddProject={() => {
        addProjectDialogOpen = true;
      }}
      onRemoveProject={(pid) => void store.removeProjectWorkspace(pid)}
      onToggleShowArchived={() => {
        store.showArchived = !store.showArchived;
      }}
      onSearch={(q) => void store.refreshSessions(q)}
      onOpenSettings={() => {
        settingsDialogOpen = true;
      }}
      onCollapse={() => store.toggleSidebar()}
    />
  </aside>

  <div
    bind:this={workspaceBodyEl}
    class="workspace-body"
    data-stage-open={splitStageActive}
    data-stage-mode={stageMode}
    style:--stage-width={`${Math.round(store.stageSplitRatio * 1000) / 10}%`}
  >
  {#if splitStageActive}
    <div class="stage-split-slot">
      <CanvasStage
        tiles={store.canvasTiles}
        layout={store.canvasLayout}
        focusedId={store.stageFocusedId}
        highlightedId={store.stageHighlightedId}
        mode="split"
        getCustomRenderer={(kind) => store.customizations.getRenderer(kind)}
        customVersion={store.customizations.componentVersion}
        onClose={() => withScrollAnchorPreserved(() => store.closeStage())}
        onFocusTile={(id) => store.focusCanvasTile(id)}
        onReorder={(order) => void store.arrangeCanvas(order)}
        onResizeTile={(id, size) => void store.arrangeCanvas(undefined, { [id]: size })}
        onResetLayout={() => void store.resetCanvasLayout()}
        onDismissTile={(id) => void store.dismissSurface(id)}
        onAction={(iid, msg) => void store.triggerSurfaceAction(iid, msg)}
        onDataChange={(iid, nextModel) => store.updateManagedSurfaceDataModel(iid, nextModel)}
        onCopied={(msg) => store.announce(msg)}
      />
    </div>
    <SplitDivider
      ratio={store.stageSplitRatio}
      containerEl={workspaceBodyEl}
      onChangeRatio={(next, persist = true) => store.setStageSplitRatio(next, persist)}
    />
  {/if}

  <div
    class="workspace-column"
    role="region"
    aria-label="Conversation workspace"
    data-workspace-area="conversation"
    data-drag-over={isWorkspaceDragOver}
    ondragenter={handleWorkspaceDragEnter}
    ondragover={handleWorkspaceDragOver}
    ondragleave={handleWorkspaceDragLeave}
    ondrop={handleWorkspaceDrop}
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
      isScratch={isActiveScratch}
      gitBranch={store.gitBranch}
      worktreePath={store.activeWorktreePath}
      sidebarCollapsed={store.sidebarCollapsed}
      attentionCount={store.totalAttentionCount}
      runningCount={store.totalRunningCount}
      {changedFileCount}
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
      onFork={() => void store.createFork()}
      onToggleFilesDrawer={() => {
        store.filesDrawerOpen = !store.filesDrawerOpen;
      }}
      onToggleStage={() => withScrollAnchorPreserved(() => store.toggleStage())}
      onSelectStageTab={(tab) => store.setStageMobileTab(tab)}
      onIsolateWorktree={() => void store.isolateActiveThreadWorktree()}
      onToggleAllWork={toggleAllWork}
      onOpenSettings={() => {
        settingsDialogOpen = true;
      }}
    />

    <!-- svelte-ignore a11y_no_noninteractive_tabindex (keyboard access to the scroll container) -->
    <main
      bind:this={timelineEl}
      id="main-content"
      tabindex="0"
      class="timeline-viewport messages-timeline-scroll"
      hidden={tabStageActive}
      class:hydrating={hideWhileHydrating}
      onscroll={handleTimelineScroll}
    >
      <div class="transcript-inner">
        {#if store.authRequired || (!store.connected && store.connectionError)}
          <section class="status-banner" role="alert">
            <div class="status-banner-icon">
              <Icon name={store.authRequired ? 'key-round' : 'triangle-alert'} size={16} />
            </div>
            <div class="status-banner-copy">
              <h2>{store.authRequired ? 'Authentication required' : 'Server disconnected'}</h2>
              <p>{store.authRequired ? (store.authToken ? "The server rejected this token." : "Enter your server token to connect.") : store.connectionError}</p>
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
          <div class="timeline-row-anchor" data-row-id={row.id}>
          {#if row.rowKind === 'message'}
            <MessageRow
              role={row.item.kind}
              text={row.item.text}
              attachments={row.item.kind === 'user' ? row.item.attachments : undefined}
              done={row.item.kind === 'assistant' ? row.item.done : true}
              perfRunId={row.item.kind === 'assistant' ? row.item.perfRunId : undefined}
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
          {:else if row.rowKind === 'inline-surface'}
            {#if row.surface.payload.kind === 'a2ui'}
              <A2UISurface
                surface={surfaceRecordToA2UIState(row.surface)}
                instanceId={row.surface.instanceId}
                title={row.surface.payload.title ?? null}
                stale={row.surface.stale}
                lastInteraction={row.surface.lastInteraction ?? null}
                getCustomRenderer={(kind) => store.customizations.getRenderer(kind)}
                customVersion={store.customizations.componentVersion}
                onAction={(msg) => void store.triggerSurfaceAction(row.surface.instanceId, msg)}
                onDataChange={(_sid, nextModel) =>
                  store.updateManagedSurfaceDataModel(row.surface.instanceId, nextModel)}
                onPin={() => withScrollAnchorPreserved(() => void store.promoteSurface(row.surface.instanceId))}
                onCopied={(msg) => store.announce(msg)}
              />
            {/if}
          {:else if row.rowKind === 'promoted-pill'}
            {#if row.liveOnCanvas}
              <button
                type="button"
                class="promoted-pill"
                onclick={() => store.jumpToCanvasTile(row.surface.instanceId)}
                aria-label="Jump to {row.surface.payload.title || row.surface.surfaceId} on Canvas"
              >
                <Icon name="layout-dashboard" size={13} />
                <span class="promoted-pill-title">{row.surface.payload.title || row.surface.surfaceId}</span>
                <span class="promoted-pill-sep">·</span>
                <span class="promoted-pill-meta">Live on Canvas</span>
                <Icon name="arrow-up-right" size={13} />
              </button>
            {:else}
              <div class="promoted-pill retired" role="note">
                <Icon name="layout-dashboard" size={13} />
                <span class="promoted-pill-title">{row.surface.payload.title || row.surface.surfaceId}</span>
                <span class="promoted-pill-sep">·</span>
                <span class="promoted-pill-meta">Removed</span>
              </div>
            {/if}
          {:else if row.rowKind === 'earlier-surfaces'}
            <details class="earlier-cards-group">
              <summary class="earlier-cards-summary">
                <Icon name="layers" size={13} />
                <span>Earlier cards ({row.surfaces.length})</span>
              </summary>
              <div class="earlier-cards-body">
                {#each row.surfaces as sf (sf.instanceId)}
                  {#if sf.payload.kind === 'a2ui'}
                    <A2UISurface
                      surface={surfaceRecordToA2UIState(sf)}
                      instanceId={sf.instanceId}
                      title={sf.payload.title ?? null}
                      stale={sf.stale}
                      lastInteraction={sf.lastInteraction ?? null}
                      getCustomRenderer={(kind) => store.customizations.getRenderer(kind)}
                      customVersion={store.customizations.componentVersion}
                      onAction={(msg) => void store.triggerSurfaceAction(sf.instanceId, msg)}
                      onDataChange={(_sid, nextModel) =>
                        store.updateManagedSurfaceDataModel(sf.instanceId, nextModel)}
                      onPin={() => withScrollAnchorPreserved(() => void store.promoteSurface(sf.instanceId))}
                      onCopied={(msg) => store.announce(msg)}
                    />
                  {/if}
                {/each}
              </div>
            </details>
          {:else if row.rowKind === 'surface-action'}
            <div class="surface-action-chip" role="status">
              <Icon name="corner-down-left" size={12} />
              <span class="surface-action-title">{row.item.title}</span>
              <span class="promoted-pill-sep">·</span>
              <span class="surface-action-label">{row.item.label}</span>
              {#if row.item.mode === 'steer'}
                <span class="surface-action-mode">steer</span>
              {/if}
            </div>
          {:else if row.rowKind === 'surface'}
            {#if row.item.kind === 'a2ui'}
              <A2UISurface
                surface={row.item.surface}
                disabled={store.isRunning}
                getCustomRenderer={(kind) => store.customizations.getRenderer(kind)}
                customVersion={store.customizations.componentVersion}
                onAction={(msg) => void store.triggerA2UIAction(msg)}
                onDataChange={(sid, nextModel) => store.updateA2UIDataModel(sid, nextModel)}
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
              <span class="notice-text">{row.item.text}</span>
            </div>
          {/if}
          </div>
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

    {#if stageMode === 'tabs' && (stageHasTiles || store.stageOpen)}
      <div class="stage-tab-slot" hidden={!tabStageActive}>
        <CanvasStage
          tiles={store.canvasTiles}
          layout={store.canvasLayout}
          focusedId={store.stageFocusedId}
          highlightedId={store.stageHighlightedId}
          mode="tabs"
          getCustomRenderer={(kind) => store.customizations.getRenderer(kind)}
          customVersion={store.customizations.componentVersion}
          onClose={() => store.setStageMobileTab('chat')}
          onFocusTile={(id) => store.focusCanvasTile(id)}
          onReorder={(order) => void store.arrangeCanvas(order)}
          onResizeTile={(id, size) => void store.arrangeCanvas(undefined, { [id]: size })}
          onResetLayout={() => void store.resetCanvasLayout()}
          onDismissTile={(id) => void store.dismissSurface(id)}
          onAction={(iid, msg) => void store.triggerSurfaceAction(iid, msg)}
          onDataChange={(iid, nextModel) => store.updateManagedSurfaceDataModel(iid, nextModel)}
          onCopied={(msg) => store.announce(msg)}
        />
      </div>
    {/if}

    <footer class="composer-dock" class:hydrating={hideWhileHydrating}>
      {#if !tabStageActive && !isFollowingBottom && timelineRows.length > 0}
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
        onCancel={() => void store.cancelRun()}
        onOpenModelPicker={openModelPicker}
        onSetReasoningEffort={(effort) => store.setReasoningEffort(effort)}
        onCycleReasoningEffort={() => void store.cycleReasoningEffort()}
        onSetPermissionMode={(mode) => store.setPermissionMode(mode)}
        onEditQueueItem={(entryId, text, kind) => void store.editQueueItem(entryId, text, kind)}
        onRemoveQueueItem={(entryId) => void store.removeQueueItem(entryId)}
        onWithdrawLastQueueItem={() => void store.withdrawLastQueueItem()}
        onInterruptDecision={(decs) => void store.submitInterruptDecisions(decs)}
        onAskUserSubmit={(reqId, ans, cust, cancelled) =>
          void store.answerAskUser(reqId, ans, cust, cancelled)}
      />
    </footer>
  </div>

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
  </div>
</div>

<!-- Mobile Sessions Navigation Drawer (native modal <dialog>) -->
<dialog
  bind:this={mobileDrawerEl}
  class="drawer-dialog"
  {...{ closedby: 'any' } as Record<string, string>}
  aria-label="Projects and threads drawer"
  onclose={() => {
    if (mobileDrawerEl) mobileDrawerEl.returnValue = '';
  }}
>
  <SidebarRail
    idPrefix="mobile"
    projects={store.projects}
    hubEnabled={store.hubEnabled}
    activeProjectId={store.activeProjectId}
    activeThreadId={store.threadId}
    projectSessions={store.projectSessions}
    collapsedProjects={store.collapsedProjects}
    showArchived={store.showArchived}
    loading={store.sessionsLoading}
    authRequired={store.authRequired}
    {connectionState}
    getThreadStatus={(pid, tid) => store.getThreadStatus(pid, tid)}
    isThreadUnread={(pid, tid) => store.isThreadUnread(pid, tid)}
    onQuickWork={() => {
      void store.startQuickWork();
      closeMobileDrawer();
      composerRef?.focusInput();
    }}
    onNewThreadInProject={(pid) => {
      void store.startNewThreadInProject(pid);
      closeMobileDrawer();
      composerRef?.focusInput();
    }}
    onSelectThread={(pid, sid) => {
      void store.openSession(sid, pid);
      closeMobileDrawer();
    }}
    onRenameSession={(pid, sid, title) => void store.renameSession(sid, title, pid)}
    onTogglePin={(pid, sid) => void store.togglePinSession(sid, pid)}
    onToggleArchive={(pid, sid) => void store.toggleArchiveSession(sid, pid)}
    onDeleteSession={(pid, sid) => void store.removeSession(sid, pid)}
    onToggleProject={(pid) => store.toggleProjectExpanded(pid)}
    onAddProject={() => {
      closeMobileDrawer();
      addProjectDialogOpen = true;
    }}
    onRemoveProject={(pid) => void store.removeProjectWorkspace(pid)}
    onToggleShowArchived={() => {
      store.showArchived = !store.showArchived;
    }}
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
  hubEnabled={store.hubEnabled}
  projects={store.projects}
  projectSessions={store.projectSessions}
  activeProjectId={store.activeProjectId}
  attentionThreads={store.attentionThreads}
  runningThreads={store.runningThreads}
  models={store.models}
  activeModel={store.modelLabel}
  activeModelDisplayName={store.modelDisplayName}
  reasoningEffort={store.reasoningEffort}
  permissionMode={store.permissionMode}
  commands={store.commands}
  customThemes={store.customThemes}
  sidebarCollapsed={store.sidebarCollapsed}
  filesDrawerOpen={store.filesDrawerOpen}
  {allWorkExpanded}
  {hasMessages}
  isRunning={store.isRunning}
  onClose={() => {
    paletteOpen = false;
  }}
  onQuickWork={(prompt) => {
    void store.startQuickWork(prompt);
    composerRef?.focusInput();
  }}
  onNewSession={() => {
    store.newSession();
    composerRef?.focusInput();
  }}
  onNewThreadInProject={(pid) => {
    void store.startNewThreadInProject(pid);
    composerRef?.focusInput();
  }}
  onAddProject={() => {
    addProjectDialogOpen = true;
  }}
  onForkSession={() => void store.createFork()}
  onCompactThread={() => void store.compactActiveThread()}
  onExportThread={(fmt) => void store.exportActiveThread(fmt)}
  onIsolateWorktree={() => void store.isolateActiveThreadWorktree()}
  onToggleFilesDrawer={() => {
    store.filesDrawerOpen = !store.filesDrawerOpen;
  }}
  onSelectSession={(pid, id) => void store.openSession(id, pid)}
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

<AddProjectDialog
  open={addProjectDialogOpen}
  onClose={() => {
    addProjectDialogOpen = false;
  }}
  onBrowse={(path) => store.browseFsDirs(path)}
  onAdd={(path, name, agent) => store.addProjectWorkspace(path, name, agent)}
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
  customThemes={store.customThemes}
  permissionMode={store.permissionMode}
  plugins={store.plugins}
  pluginErrors={store.pluginErrors}
  untrustedItems={store.untrustedItems}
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

{#if store.undoDismiss || store.toast}
  <div class="toast-stack">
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
    {#if store.undoDismiss}
      <div class="toast-banner undo-banner" data-tone="info" role="status" aria-live="polite">
        <Icon name="layout-dashboard" size={14} />
        <span>Dismissed “{store.undoDismiss.title}”</span>
        <button
          type="button"
          class="undo-action-btn"
          onclick={() => void store.restoreDismissedSurface()}
        >
          Undo
        </button>
        <button
          type="button"
          class="icon-btn toast-close"
          onclick={() => {
            store.undoDismiss = null;
          }}
          aria-label="Dismiss undo prompt"
        >
          <Icon name="x" size={13} />
        </button>
      </div>
    {/if}
  </div>
{/if}

<div class="visually-hidden" aria-live="polite" aria-atomic="true">
  {store.liveAnnouncement}
</div>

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

  .hydrating { visibility: hidden; }

  .composer-dock { position: relative; }

  .jump-latest-btn {
    position: absolute;
    inset-inline-start: 50%;
    inset-block-end: calc(100% + var(--sp-2));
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

  .toast-stack {
    position: fixed;
    inset-inline-end: max(var(--sp-4), env(safe-area-inset-right, 0px));
    inset-block-end: max(var(--sp-4), env(safe-area-inset-bottom, 0px));
    z-index: 40;
    display: flex;
    flex-direction: column;
    align-items: flex-end;
    gap: var(--sp-2);
    pointer-events: none;
  }

  .toast-banner {
    pointer-events: auto;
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

  .collapsed-project-rail {
    display: none;
  }

  @media (min-width: 60rem) {
    .collapsed-project-rail {
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: var(--sp-1h);
      padding-block: var(--sp-2h);
      background: var(--sidebar);
      border-inline-end: 1px solid var(--border-faint);
    }
  }

  .rail-pill {
    inline-size: 2rem;
    block-size: 2rem;
    border-radius: var(--r-md);
    border: 1px solid var(--border-faint);
    background: var(--surface);
    color: var(--text-muted);
    font-size: 0.7rem;
    font-weight: 600;
    display: grid;
    place-items: center;
    cursor: pointer;
  }

  .rail-pill:hover,
  .rail-pill[data-active='true'] {
    background: var(--accent-surface);
    border-color: var(--accent-border);
    color: var(--accent-text);
  }

  .rail-pill.muted {
    background: transparent;
    border-style: dashed;
  }

  .rail-divider {
    inline-size: 1.25rem;
    block-size: 1px;
    background: var(--border-faint);
    margin-block: 2px;
  }

  .timeline-row-anchor {
    display: block;
    min-inline-size: 0;
  }

  .promoted-pill {
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    max-inline-size: 100%;
    padding: 0.35rem 0.7rem;
    border-radius: var(--r-full);
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text);
    font-size: var(--text-xs);
    cursor: pointer;
    transition: border-color var(--dur-1), background var(--dur-1);
  }

  .promoted-pill:hover:not(.retired) {
    border-color: var(--accent);
    background: color-mix(in srgb, var(--accent) 8%, var(--surface));
  }

  .promoted-pill.retired {
    cursor: default;
    color: var(--text-muted);
    border-style: dashed;
    background: transparent;
  }

  .promoted-pill-title {
    font-weight: 600;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .promoted-pill-sep {
    opacity: 0.5;
  }

  .promoted-pill-meta {
    color: var(--text-muted);
    white-space: nowrap;
  }

  .earlier-cards-group {
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface);
    overflow: clip;
  }

  .earlier-cards-summary {
    display: flex;
    align-items: center;
    gap: 0.45rem;
    padding: 0.5rem 0.75rem;
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--text-muted);
    cursor: pointer;
  }

  .earlier-cards-body {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    padding: var(--sp-3);
    border-block-start: 1px solid var(--border-faint);
  }

  .surface-action-chip {
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    padding: 0.25rem 0.65rem;
    border-radius: var(--r-full);
    background: var(--wash-hover, var(--surface));
    border: 1px solid var(--border-faint);
    color: var(--text-muted);
    font-size: var(--text-xs);
    align-self: flex-end;
  }

  .surface-action-title {
    font-weight: 500;
    color: var(--text);
  }

  .surface-action-mode {
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    padding: 0.05rem 0.35rem;
    border-radius: var(--r-full);
    background: var(--accent-surface);
    color: var(--accent-text);
  }

  .undo-action-btn {
    padding: 0.2rem 0.55rem;
    border-radius: var(--r-sm);
    border: 1px solid var(--accent-border, var(--accent));
    background: var(--accent-surface, transparent);
    color: var(--accent-text, var(--accent));
    font-size: var(--text-xs);
    font-weight: 600;
    cursor: pointer;
  }
</style>
