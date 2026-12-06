<script lang="ts">
  import { onMount, tick } from 'svelte';
  import A2UISurface from './components/A2UISurface.svelte';
  import AddProjectDialog from './components/AddProjectDialog.svelte';
  import CanvasStage from './components/CanvasStage.svelte';
  import ChatHeader from './components/ChatHeader.svelte';
  import CommandPalette from './components/CommandPalette.svelte';
  import ComposerHost from './components/ComposerHost.svelte';
  import FilesDrawer from './components/FilesDrawer.svelte';
  import ProjectContextDrawer from './components/ProjectContextDrawer.svelte';
  import Icon from './components/Icon.svelte';
  import { recordRender, renderStart } from './lib/client-perf';
  import MessageRow from './components/MessageRow.svelte';
  import ModelDialog from './components/ModelDialog.svelte';
  import SaveCanvasTemplateDialog from './components/SaveCanvasTemplateDialog.svelte';
  import SettingsDialog from './components/SettingsDialog.svelte';
  import SidebarRail from './components/SidebarRail.svelte';
  import ThreadStatusLine from './components/ThreadStatusLine.svelte';
  import SplitDivider from './components/SplitDivider.svelte';
  import WorkGroup from './components/WorkGroup.svelte';
  import { formatPrettyModel } from './lib/format';
  import { surfaceRecordToA2UIState } from './lib/a2ui';
  import { isTouchCapable } from './lib/sheet';
  import { SCRATCH_PROJECT_ID, store } from './lib/state.svelte';
  import { canTriage, isSettled } from './lib/threadLifecycle';
  import {
    attachBackdropLightDismiss,
    formatDuration,
    groupTimelineRows,
    makeMonogram,
    type EditIndexEntry,
  } from './lib/timeline';
  import type { SettingsTabId, UserAttachmentPreview, UserContentPart } from './lib/types';

  let modelDialogOpen = $state(false);
  let settingsDialogOpen = $state(false);
  let settingsInitialTab = $state<SettingsTabId>('general');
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
  let transcriptInnerEl: HTMLElement | undefined = $state();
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
  const turnMeta = $derived.by(() => {
    const turnIndexByRowId = new Map<string, number>();
    const turnAnchorByRowId = new Map<string, string>();
    const userTurns: Array<{ id: string; anchorId: string; index: number; label: string }> = [];
    let currentTurnIdx = -1;
    let lastAssistantRowId: string | null = null;
    for (const row of timelineRows) {
      if ((row.rowKind === 'message' && row.item.kind === 'user') || row.rowKind === 'surface-action') {
        currentTurnIdx += 1;
        if (row.rowKind === 'message' && row.item.kind === 'user') {
          const anchorId = `turn-${userTurns.length + 1}`;
          const snippet =
            row.item.text.trim().replace(/\s+/g, ' ').slice(0, 64) || `Turn ${userTurns.length + 1}`;
          turnAnchorByRowId.set(row.id, anchorId);
          userTurns.push({
            id: row.id,
            anchorId,
            index: userTurns.length,
            label: snippet,
          });
        }
      } else if (row.rowKind === 'message' && row.item.kind === 'assistant' && row.item.done) {
        lastAssistantRowId = row.id;
      }
      if (currentTurnIdx >= 0) {
        turnIndexByRowId.set(row.id, currentTurnIdx);
      }
    }
    return { turnIndexByRowId, turnAnchorByRowId, userTurns, lastAssistantRowId };
  });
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

  // Smart internal follow-bottom scrolling (never forces scroll once user scrolls up).
  // Re-runs on threadId / hydration completion and uses a double-rAF so WebKit/Safari
  // reliably lands at the latest message after layout & visibility settle.
  $effect(() => {
    void store.threadId;
    const hydrating = hideWhileHydrating;
    const hydrated = store.activeThread.hydrated;
    const count = store.items.length;
    const last = store.items[count - 1];
    const tailLen =
      last && (last.kind === 'assistant' || last.kind === 'reasoning') ? last.text.length : 0;
    const isRunning = store.isRunning;

    if (hydrating) return;
    void hydrated; // re-run when hydration completes
    // An empty thread shows the welcome screen, which must start at its top (it can be taller than
    // a short viewport, e.g. the folded Duo in landscape), so only follow the bottom of real content.
    if (!isFollowingBottom || !(count > 0 || tailLen > 0 || isRunning)) return;

    let cancelled = false;
    let raf1: number | null = null;
    let raf2: number | null = null;

    const pin = () => {
      if (cancelled || !timelineEl || !isFollowingBottom) return;
      timelineEl.scrollTop = timelineEl.scrollHeight;
    };

    void tick().then(() => {
      pin();
      raf1 = requestAnimationFrame(() => {
        pin();
        raf2 = requestAnimationFrame(pin);
      });
    });

    return () => {
      cancelled = true;
      if (raf1 !== null) cancelAnimationFrame(raf1);
      if (raf2 !== null) cancelAnimationFrame(raf2);
    };
  });

  // Keep pinned to the bottom when async content (markdown, highlight.js, tables) or viewport
  // geometry changes while following bottom — without disturbing scrolled-up readers.
  $effect(() => {
    const scroller = timelineEl;
    const inner = transcriptInnerEl;
    if (!scroller || !inner || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => {
      const hasTranscript = store.items.length > 0 || store.isRunning;
      if (isFollowingBottom && hasTranscript && !hideWhileHydrating && timelineEl) {
        timelineEl.scrollTop = timelineEl.scrollHeight;
      }
    });
    ro.observe(inner);
    ro.observe(scroller);
    return () => ro.disconnect();
  });

  const PRESET_CANVAS_COLORS: Record<string, [string, string]> = {
    't3-slate': ['#fcfcfc', '#0a0a0a'],
    omarchy: ['#e6e7ed', '#1a1b26'],
    paper: ['#faf8f3', '#1c1a17'],
  };

  // Sync <meta name="theme-color"> with the actual resolved canvas color whenever theme,
  // preset, custom themes, or OS color-scheme change (including system mode on non-default presets).
  function rgbToHex(color: string): string {
    const m = /^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i.exec(color.trim());
    if (!m) return color.trim();
    const hex = (n: string) => Math.max(0, Math.min(255, Number(n))).toString(16).padStart(2, '0');
    return `#${hex(m[1])}${hex(m[2])}${hex(m[3])}`;
  }

  function resolvePresetCanvasPair(): [string, string] {
    const preset = store.preset;
    const builtin = PRESET_CANVAS_COLORS[preset];
    if (builtin) return builtin;
    const custom = store.customThemes.find((t) => t.id === preset);
    const rawCanvas = custom?.seeds?.['--canvas'];
    if (typeof rawCanvas === 'string') {
      const ld = /light-dark\(\s*([^,]+)\s*,\s*([^)]+)\s*\)/i.exec(rawCanvas);
      if (ld) return [ld[1].trim(), ld[2].trim()];
      const trimmed = rawCanvas.trim();
      if (trimmed) return [trimmed, trimmed];
    }
    return PRESET_CANVAS_COLORS['t3-slate'];
  }

  let lastAppliedThemeColor: string | null = null;

  function syncResolvedThemeColor() {
    if (typeof document === 'undefined' || typeof window === 'undefined') return;
    const resolved = window.getComputedStyle(document.documentElement).backgroundColor;
    const resolvedHex =
      resolved && resolved !== 'rgba(0, 0, 0, 0)' && resolved !== 'transparent'
        ? rgbToHex(resolved)
        : null;
    const [lightBg, darkBg] = resolvePresetCanvasPair();
    const custom = store.customThemes.find((t) => t.id === store.preset);
    const singleMode =
      custom && Array.isArray(custom.modes) && custom.modes.length === 1 ? custom.modes[0] : null;
    const explicitMode =
      store.theme === 'light' || store.theme === 'dark' ? store.theme : singleMode;
    const prefersDark = Boolean(window.matchMedia?.('(prefers-color-scheme: dark)').matches);

    const activeHex = explicitMode
      ? (resolvedHex ?? (explicitMode === 'dark' ? darkBg : lightBg))
      : prefersDark
        ? darkBg
        : lightBg;

    if (activeHex === lastAppliedThemeColor) return;
    lastAppliedThemeColor = activeHex;

    // Replace <meta name="theme-color"> with a fresh un-media-scoped tag so iOS Safari and
    // standalone Web.app immediately repaint the status bar / browser chrome on theme or OS change.
    const head = document.head;
    if (!head) return;
    const existing = head.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]');
    for (const el of existing) el.remove();
    const nextMeta = document.createElement('meta');
    nextMeta.name = 'theme-color';
    nextMeta.content = activeHex;
    head.appendChild(nextMeta);
  }

  // Thread lifecycle wiring shared by the desktop rail and the mobile drawer.
  const sidebarLifecycle = $derived({
    lifecycleNow: store.lifecycleNow,
    autoSettleDays: store.autoSettleDays,
    layout: store.sidebarLayout,
    getRunStartedAt: (pid: string, tid: string) => store.getThreadRunStartedAt(pid, tid),
    undo: store.lifecycleUndo,
    onSettle: (pid: string, sid: string) => void store.settleThread(sid, pid),
    onUnsettle: (pid: string, sid: string) => void store.unsettleThread(sid, pid),
    onSnooze: (pid: string, sid: string, until: string) => void store.snoozeThread(sid, until, pid),
    onWake: (pid: string, sid: string) => void store.wakeThread(sid, pid),
    onMarkUnread: (pid: string, sid: string) => void store.markThreadUnread(sid, pid),
    onMarkVisited: (pid: string, sid: string) => void store.markThreadVisited(sid, pid),
    onUndo: () => store.runLifecycleUndo(),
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
    void store.theme;
    void store.preset;
    void store.customThemes.length;
    void store.customizations.componentVersion;
    const raf = requestAnimationFrame(syncResolvedThemeColor);
    const mql = window.matchMedia?.('(prefers-color-scheme: dark)');
    const onSchemeChange = () => requestAnimationFrame(syncResolvedThemeColor);
    mql?.addEventListener('change', onSchemeChange);
    return () => {
      cancelAnimationFrame(raf);
      mql?.removeEventListener('change', onSchemeChange);
    };
  });

  // Keep active turn synchronized for the left-edge minimap (aria-current + Safari/Firefox fallback).
  $effect(() => {
    const scroller = timelineEl;
    const turns = turnMeta.userTurns;
    if (!scroller || turns.length < 2 || typeof IntersectionObserver === 'undefined') {
      activeTurnId = turns[turns.length - 1]?.anchorId ?? null;
      return;
    }
    const visible = new Set<string>();
    const syncActive = () => {
      for (const t of turns) {
        if (visible.has(t.anchorId)) {
          activeTurnId = t.anchorId;
          return;
        }
      }
      // Fallback when scrolled between anchors: pick the last turn above the viewport midpoint.
      const mid = scroller.scrollTop + scroller.clientHeight * 0.35;
      let best = turns[0].anchorId;
      for (const t of turns) {
        const el = scroller.querySelector<HTMLElement>(`#${CSS.escape(t.anchorId)}`);
        if (el && el.offsetTop <= mid) best = t.anchorId;
      }
      activeTurnId = best;
    };
    const io = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          const id = (entry.target as HTMLElement).id;
          if (!id) continue;
          if (entry.isIntersecting) visible.add(id);
          else visible.delete(id);
        }
        syncActive();
      },
      { root: scroller, rootMargin: '-12% 0px -65% 0px', threshold: 0 },
    );
    for (const t of turns) {
      const el = scroller.querySelector<HTMLElement>(`#${CSS.escape(t.anchorId)}`);
      if (el) io.observe(el);
    }
    syncActive();
    return () => io.disconnect();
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
    const root = document.documentElement;
    const desktop = window.matchMedia('(min-width: 60rem)');
    const duoDesktop = window.matchMedia('(min-width: 56rem)');
    const onLayoutChange = () => {
      if (isPersistentSidebarViewport()) closeMobileDrawer();
    };
    desktop.addEventListener('change', onLayoutChange);
    duoDesktop.addEventListener('change', onLayoutChange);
    const vv = window.visualViewport;
    let vvRaf: number | null = null;
    let settleTimers: number[] = [];
    let wasPinned = false;
    // Track resting viewport height per width so iOS Safari shrinking both innerHeight and
    // clientHeight alongside visualViewport (e.g. closed landscape with position:fixed shell)
    // still detects the on-screen keyboard reliably.
    let baselineWidth = Math.round(vv?.width ?? window.innerWidth);
    let baselineHeight = Math.max(window.innerHeight, root.clientHeight, Math.round(vv?.height ?? 0));

    const clearSettleTimers = () => {
      for (const id of settleTimers) window.clearTimeout(id);
      settleTimers = [];
    };

    const resetOuterScroll = () => {
      if (window.scrollY !== 0 || window.scrollX !== 0) {
        window.scrollTo(0, 0);
      }
      if (root.scrollTop !== 0) root.scrollTop = 0;
      if (document.body && document.body.scrollTop !== 0) document.body.scrollTop = 0;
      if (workspaceBodyEl && workspaceBodyEl.scrollTop !== 0) workspaceBodyEl.scrollTop = 0;
    };

    const isEditableFocused = () => {
      const el = document.activeElement;
      if (!el) return false;
      const tag = el.tagName;
      return tag === 'TEXTAREA' || tag === 'INPUT' || (el as HTMLElement).isContentEditable;
    };

    const isComposerFocused = () => document.activeElement?.id === 'ara-prompt-input';

    const syncViewport = () => {
      vvRaf = null;
      const touch = isTouchCapable();
      const editable = isEditableFocused();
      if (!vv) {
        const kb = touch && isComposerFocused() && window.innerHeight < 540;
        vvPinned = false;
        mobileKeyboardOpen = kb;
        shellHeight = null;
        shellTop = null;
        root.dataset.vvPinned = 'false';
        root.dataset.keyboardOpen = String(kb);
        root.dataset.vvCramped = 'false';
        root.style.removeProperty('--vv-height');
        root.style.removeProperty('--vv-top');
        if (wasPinned) {
          wasPinned = false;
          resetOuterScroll();
        }
        return;
      }

      const unzoomed = Math.abs(vv.scale - 1) < 0.05;
      const curWidth = Math.round(vv.width);
      const curMeasuredHeight = Math.max(window.innerHeight, root.clientHeight, Math.round(vv.height));
      if (Math.abs(curWidth - baselineWidth) > 16) {
        // Orientation or fold changed: reset baseline to the new pose's height.
        baselineWidth = curWidth;
        baselineHeight = curMeasuredHeight;
      } else if (!editable && unzoomed) {
        // Resting state (no input focused): keep baseline synced with Safari's toolbar height.
        baselineHeight = curMeasuredHeight;
      } else if (curMeasuredHeight > baselineHeight) {
        baselineHeight = curMeasuredHeight;
      }

      // Recent iOS Safari can shrink both window.innerHeight and clientHeight together with
      // visualViewport when the keyboard opens; comparing against baselineHeight catches it reliably.
      const layoutHeight = Math.max(window.innerHeight, root.clientHeight, baselineHeight);
      const heightDelta = layoutHeight - vv.height;
      const softKeyboardOpen = heightDelta > 80;
      // On iPadOS, a minimized floating keyboard shortcut bar (~55-68px) can shift vv.offsetTop
      // and/or shrink vv.height by less than 80px; pin in either case so the header stays visible.
      const floatingBarShifted = vv.offsetTop > 4 || heightDelta > 40;
      const shouldPin = touch && unzoomed && editable && (softKeyboardOpen || floatingBarShifted);
      const keyboardOpen = touch && unzoomed && editable && softKeyboardOpen;
      // Only collapse .topbar when visual height is too short to fit both header (44px) and
      // compact composer (~48px) with breathing room (e.g. iPhone 17e / 18 Pro Safari landscape).
      const cramped = shouldPin && isComposerFocused() && vv.height < 115;

      if (shouldPin) {
        // If Safari shifted vv.offsetTop without shrinking vv.height (floating shortcut bar),
        // clamp the pinned height to the visible band above the bottom inset.
        const effectiveHeight =
          vv.offsetTop > 4 && vv.offsetTop + vv.height > layoutHeight + 2
            ? Math.max(120, layoutHeight - vv.offsetTop)
            : vv.height;
        const hPx = `${Math.round(effectiveHeight)}px`;
        const topPx = `${Math.round(vv.offsetTop)}px`;
        vvPinned = true;
        mobileKeyboardOpen = keyboardOpen;
        shellHeight = hPx;
        shellTop = topPx;
        root.dataset.vvPinned = 'true';
        root.dataset.keyboardOpen = String(keyboardOpen);
        root.dataset.vvCramped = String(cramped);
        root.style.setProperty('--vv-height', hPx);
        root.style.setProperty('--vv-top', topPx);
        if (workspaceBodyEl && workspaceBodyEl.scrollTop !== 0) {
          workspaceBodyEl.scrollTop = 0;
        }
        if (isFollowingBottom && timelineEl && !hideWhileHydrating) {
          timelineEl.scrollTop = timelineEl.scrollHeight;
        }
        wasPinned = true;
      } else {
        vvPinned = false;
        mobileKeyboardOpen = false;
        shellHeight = null;
        shellTop = null;
        root.dataset.vvPinned = 'false';
        root.dataset.keyboardOpen = 'false';
        root.dataset.vvCramped = 'false';
        root.style.removeProperty('--vv-height');
        root.style.removeProperty('--vv-top');
        if (wasPinned || root.scrollTop !== 0 || window.scrollY !== 0 || (workspaceBodyEl && workspaceBodyEl.scrollTop !== 0)) {
          wasPinned = false;
          resetOuterScroll();
        }
        if (isFollowingBottom && timelineEl && !hideWhileHydrating) {
          timelineEl.scrollTop = timelineEl.scrollHeight;
        }
      }
    };

    const scheduleViewportSync = () => {
      if (vvRaf === null) vvRaf = requestAnimationFrame(syncViewport);
    };

    // iOS reports visualViewport changes late after focusin/focusout/orientation/fold/pageshow.
    const scheduleViewportSyncWithSettle = () => {
      scheduleViewportSync();
      clearSettleTimers();
      settleTimers.push(
        window.setTimeout(scheduleViewportSync, 120),
        window.setTimeout(scheduleViewportSync, 350),
      );
    };

    // Publish initial root attributes immediately
    syncViewport();

    vv?.addEventListener('resize', scheduleViewportSync);
    vv?.addEventListener('scroll', scheduleViewportSync);
    window.addEventListener('scroll', scheduleViewportSync, { passive: true });
    window.addEventListener('resize', scheduleViewportSyncWithSettle);
    window.addEventListener('orientationchange', scheduleViewportSyncWithSettle);
    window.addEventListener('pageshow', scheduleViewportSyncWithSettle);
    document.addEventListener('visibilitychange', scheduleViewportSyncWithSettle);
    document.addEventListener('focusin', scheduleViewportSyncWithSettle);
    document.addEventListener('focusout', scheduleViewportSyncWithSettle);

    return () => {
      desktop.removeEventListener('change', onLayoutChange);
      duoDesktop.removeEventListener('change', onLayoutChange);
      if (vvRaf !== null) cancelAnimationFrame(vvRaf);
      clearSettleTimers();
      vv?.removeEventListener('resize', scheduleViewportSync);
      vv?.removeEventListener('scroll', scheduleViewportSync);
      window.removeEventListener('scroll', scheduleViewportSync);
      window.removeEventListener('resize', scheduleViewportSyncWithSettle);
      window.removeEventListener('orientationchange', scheduleViewportSyncWithSettle);
      window.removeEventListener('pageshow', scheduleViewportSyncWithSettle);
      document.removeEventListener('visibilitychange', scheduleViewportSyncWithSettle);
      document.removeEventListener('focusin', scheduleViewportSyncWithSettle);
      document.removeEventListener('focusout', scheduleViewportSyncWithSettle);
      root.style.removeProperty('--vv-height');
      root.style.removeProperty('--vv-top');
      delete root.dataset.vvPinned;
      delete root.dataset.keyboardOpen;
      delete root.dataset.vvCramped;
      store.disconnect();
    };
  });

  let lastTimelineClientHeight = 0;

  function handleTimelineScroll() {
    if (!timelineEl || hideWhileHydrating) return;
    // If container height changed (fold, rotation, keyboard), keep following bottom rather than
    // mistaking a shrink-induced scroll event for the user scrolling up.
    if (lastTimelineClientHeight > 0 && timelineEl.clientHeight !== lastTimelineClientHeight) {
      lastTimelineClientHeight = timelineEl.clientHeight;
      if (isFollowingBottom) {
        timelineEl.scrollTop = timelineEl.scrollHeight;
        return;
      }
    }
    lastTimelineClientHeight = timelineEl.clientHeight;
    const distanceFromBottom =
      timelineEl.scrollHeight - timelineEl.scrollTop - timelineEl.clientHeight;
    isFollowingBottom = distanceFromBottom < 48;
  }

  function jumpToLatest() {
    isFollowingBottom = true;
    if (timelineEl) {
      const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
      timelineEl.scrollTo({
        top: timelineEl.scrollHeight,
        behavior: reduced ? 'auto' : 'smooth',
      });
    }
  }

  function jumpToTurn(anchorId: string) {
    const scroller = timelineEl;
    if (!scroller) return;
    const target = scroller.querySelector<HTMLElement>(`#${CSS.escape(anchorId)}`);
    if (!target) return;
    isFollowingBottom = false;
    activeTurnId = anchorId;
    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    const top = Math.max(0, target.offsetTop - 16);
    scroller.scrollTo({ top, behavior: reduced ? 'auto' : 'smooth' });
    target.focus({ preventScroll: true });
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

    // Ignore global shortcuts while any modal dialog is open (except Escape, handled natively
    // by <dialog>, and the shortcut that toggles the currently open surface closed).
    const anyModalOpen =
      paletteOpen ||
      modelDialogOpen ||
      settingsDialogOpen ||
      addProjectDialogOpen ||
      Boolean(mobileDrawerEl?.open) ||
      Boolean(document.querySelector('dialog[open]'));

    if (anyModalOpen) {
      if (mod && key === 'k' && paletteOpen) {
        event.preventDefault();
        paletteOpen = false;
      } else if (mod && key === 'b' && mobileDrawerEl?.open) {
        event.preventDefault();
        closeMobileDrawer();
      } else if (mod && event.shiftKey && key === 'm' && modelDialogOpen) {
        event.preventDefault();
        modelDialogOpen = false;
      } else if (mod && key === ',' && settingsDialogOpen) {
        event.preventDefault();
        settingsDialogOpen = false;
      }
      return;
    }

    if (mod && key === 'k') {
      event.preventDefault();
      openPalette();
      return;
    }

    if (mod && key === 'b') {
      event.preventDefault();
      if (isPersistentSidebarViewport()) {
        store.toggleSidebar();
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

    if (mod && event.shiftKey && key === 's') {
      event.preventDefault();
      toggleSettleActiveThread();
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

  // Pointer tap / swipe-up dismissal for floating notifications
  let toastPointer: { id: number; startX: number; startY: number; kind: 'toast' | 'undo' } | null = null;
  let toastDragY = $state(0);
  let undoDragY = $state(0);

  function handleToastPointerDown(kind: 'toast' | 'undo', event: PointerEvent) {
    if (event.button !== 0 && event.pointerType === 'mouse') return;
    if ((event.target as HTMLElement | null)?.closest('button')) return;
    toastPointer = { id: event.pointerId, startX: event.clientX, startY: event.clientY, kind };
    if (kind === 'toast') store.pauseToastTimer();
    else store.pauseUndoTimer();
  }

  function handleToastPointerMove(kind: 'toast' | 'undo', event: PointerEvent) {
    if (!toastPointer || toastPointer.id !== event.pointerId || toastPointer.kind !== kind) return;
    const dy = event.clientY - toastPointer.startY;
    const offset = Math.min(0, Math.max(-48, dy));
    if (kind === 'toast') toastDragY = offset;
    else undoDragY = offset;
  }

  function handleToastPointerEnd(kind: 'toast' | 'undo', event: PointerEvent, cancelled = false) {
    if (!toastPointer || toastPointer.id !== event.pointerId || toastPointer.kind !== kind) return;
    const dx = event.clientX - toastPointer.startX;
    const dy = event.clientY - toastPointer.startY;
    toastPointer = null;
    if (kind === 'toast') toastDragY = 0;
    else undoDragY = 0;

    if (cancelled) {
      if (kind === 'toast') store.resumeToastTimer();
      else store.resumeUndoTimer();
      return;
    }

    const swipedUp = dy <= -20 && Math.abs(dy) > Math.abs(dx);
    const tapped =
      kind === 'toast' &&
      Math.hypot(dx, dy) < 6 &&
      (event.pointerType !== 'mouse' || !(window.getSelection()?.toString().length));

    if (swipedUp || tapped) {
      if (kind === 'toast') store.dismissToast();
      else store.dismissUndo();
      return;
    }

    if (kind === 'toast') store.resumeToastTimer();
    else store.resumeUndoTimer();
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
  data-stage-open={stagePinnedOpen ? 'true' : 'false'}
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
        title="New chat"
        aria-label="New chat"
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
      {...sidebarLifecycle}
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
        tiles={store.activePageCanvasTiles}
        layout={store.canvasLayout}
        pages={store.canvasPages}
        activePageId={store.activeCanvasPageId}
        unreadByPage={store.canvasUnreadByPage}
        focusedId={store.stageFocusedId}
        highlightedId={store.stageHighlightedId}
        mode="split"
        templates={store.canvasTemplates}
        hasSaveableTiles={store.hasSaveableCanvasTiles}
        getCustomRenderer={(kind) => store.customizations.getRenderer(kind)}
        customVersion={store.customizations.componentVersion}
        onClose={() => withScrollAnchorPreserved(() => store.closeStage())}
        onFocusTile={(id) => store.focusCanvasTile(id)}
        onReorder={(order) => void store.arrangeCanvas(order, undefined, store.activeCanvasPageId)}
        onResizeTile={(id, size) => void store.arrangeCanvas(undefined, { [id]: size })}
        onResetLayout={() => void store.resetCanvasLayout()}
        onDismissTile={(id) => void store.dismissSurface(id)}
        onAction={(iid, msg) => void store.triggerSurfaceAction(iid, msg)}
        onDataChange={(iid, nextModel) => store.updateManagedSurfaceDataModel(iid, nextModel)}
        onSelectPage={(pid) => store.selectCanvasPage(pid)}
        onCreatePage={(title, afterId) => void store.createCanvasPage(title, afterId)}
        onRenamePage={(pid, title) => void store.renameCanvasPage(pid, title)}
        onReorderPages={(pageOrder) => void store.reorderCanvasPages(pageOrder)}
        onRemovePage={(pid) => void store.removeCanvasPage(pid)}
        onMoveTileToPage={(iid, targetPid) => void store.moveCanvasTileToPage(iid, targetPid)}
        onApplyTemplate={(name, applyMode) =>
          void store.applyCanvasTemplate(name, applyMode ? { mode: applyMode } : undefined)}
        onOpenSaveTemplate={() => {
          void store.refreshCanvasTemplates();
          store.saveCanvasTemplateDialogOpen = true;
        }}
        onRefreshTemplates={() => void store.refreshCanvasTemplates()}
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
    data-empty-landing={isEmptyLanding ? 'true' : undefined}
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
        store.toggleFilesDrawer();
      }}
      onToggleStage={() => withScrollAnchorPreserved(() => store.toggleStage())}
      onSelectStageTab={(tab) => store.setStageMobileTab(tab)}
      onIsolateWorktree={() => void store.isolateActiveThreadWorktree()}
      onToggleAllWork={toggleAllWork}
      onOpenSettings={() => {
        settingsDialogOpen = true;
      }}
    />

    <div class="timeline-stage" hidden={tabStageActive}>
      <!-- svelte-ignore a11y_no_noninteractive_tabindex (keyboard access to the scroll container) -->
      <main
        bind:this={timelineEl}
        id="main-content"
        tabindex="0"
        class="timeline-viewport messages-timeline-scroll"
        class:hydrating={hideWhileHydrating}
        onscroll={handleTimelineScroll}
      >
        <div bind:this={transcriptInnerEl} class="transcript-inner">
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
              <span class="welcome-mark" aria-hidden="true">
                {isActiveScratch ? '✦' : makeMonogram(store.workspaceName)}
              </span>
              <h2>{store.workspaceName}</h2>
              <p>
                <span class="welcome-model">{formatPrettyModel(store.modelLabel, store.modelDisplayName)}</span>
                {#if store.gitBranch && store.projectMode !== 'chat'}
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
                  <span class="starter-label">{prompt}</span>
                  <span class="starter-enter" aria-hidden="true">
                    <Icon name="chevron-right" size={15} />
                  </span>
                </button>
              {/each}
            </div>
          </section>
        {/if}

        {#each timelineRows as row (row.id)}
          {@const turnAnchor = turnMeta.turnAnchorByRowId.get(row.id)}
          {@const rowTurnIndex = turnMeta.turnIndexByRowId.get(row.id) ?? -1}
          <!-- svelte-ignore a11y_no_noninteractive_tabindex (programmatic focus target for turn minimap jump) -->
          <div
            class="timeline-row-anchor"
            id={turnAnchor}
            tabindex={turnAnchor ? -1 : undefined}
            data-row-id={row.id}
            data-turn-anchor={turnAnchor ? '' : undefined}
          >
          {#if row.rowKind === 'message'}
            <MessageRow
              role={row.item.kind}
              text={row.item.text}
              attachments={row.item.kind === 'user' ? row.item.attachments : undefined}
              done={row.item.kind === 'assistant' ? row.item.done : true}
              perfRunId={row.item.kind === 'assistant' ? row.item.perfRunId : undefined}
              timestamp={row.item.kind === 'assistant'
                ? (row.item.completedAtMs ??
                  (row.id === turnMeta.lastAssistantRowId
                    ? (activeSummary?.last_run_completed_at ?? activeSummary?.updated_at ?? null)
                    : null))
                : undefined}
              onReusePrompt={row.item.kind === 'user' ? handleReusePrompt : undefined}
              onFork={row.item.kind === 'assistant' && !store.isRunning && store.connected && rowTurnIndex >= 0
                ? () => void store.createFork(rowTurnIndex)
                : undefined}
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

      {#if turnMeta.userTurns.length >= 2 && !hideWhileHydrating}
        <nav class="turn-minimap" aria-label="Conversation turns">
          {#each turnMeta.userTurns as turn (turn.id)}
            <a
              href="#{turn.anchorId}"
              class="turn-tick"
              class:target-current={activeTurnId === turn.anchorId}
              aria-current={activeTurnId === turn.anchorId ? 'true' : undefined}
              aria-label="Turn {turn.index + 1}: {turn.label}"
              title="Turn {turn.index + 1}: {turn.label}"
              onclick={(e) => {
                e.preventDefault();
                jumpToTurn(turn.anchorId);
              }}
            >
              <span class="turn-tick-bar" aria-hidden="true"></span>
            </a>
          {/each}
        </nav>
      {/if}

      {#if !isFollowingBottom && timelineRows.length > 0 && !mobileKeyboardOpen && !vvPinned}
        <button
          type="button"
          class="jump-latest-btn"
          onclick={jumpToLatest}
          aria-label="Jump to latest message"
          title="Jump to latest message"
        >
          <Icon name="arrow-down" size={15} />
          <span class="jump-latest-label">Latest</span>
        </button>
      {/if}
    </div>

    {#if stageMode === 'tabs' && (stageHasTiles || store.stageOpen)}
      <div class="stage-tab-slot" hidden={!tabStageActive}>
        <CanvasStage
          tiles={store.activePageCanvasTiles}
          layout={store.canvasLayout}
          pages={store.canvasPages}
          activePageId={store.activeCanvasPageId}
          unreadByPage={store.canvasUnreadByPage}
          focusedId={store.stageFocusedId}
          highlightedId={store.stageHighlightedId}
          mode="tabs"
          templates={store.canvasTemplates}
          hasSaveableTiles={store.hasSaveableCanvasTiles}
          getCustomRenderer={(kind) => store.customizations.getRenderer(kind)}
          customVersion={store.customizations.componentVersion}
          onClose={() => store.setStageMobileTab('chat')}
          onFocusTile={(id) => store.focusCanvasTile(id)}
          onReorder={(order) => void store.arrangeCanvas(order, undefined, store.activeCanvasPageId)}
          onResizeTile={(id, size) => void store.arrangeCanvas(undefined, { [id]: size })}
          onResetLayout={() => void store.resetCanvasLayout()}
          onDismissTile={(id) => void store.dismissSurface(id)}
          onAction={(iid, msg) => void store.triggerSurfaceAction(iid, msg)}
          onDataChange={(iid, nextModel) => store.updateManagedSurfaceDataModel(iid, nextModel)}
          onSelectPage={(pid) => store.selectCanvasPage(pid)}
          onCreatePage={(title, afterId) => void store.createCanvasPage(title, afterId)}
          onRenamePage={(pid, title) => void store.renameCanvasPage(pid, title)}
          onReorderPages={(pageOrder) => void store.reorderCanvasPages(pageOrder)}
          onRemovePage={(pid) => void store.removeCanvasPage(pid)}
          onMoveTileToPage={(iid, targetPid) => void store.moveCanvasTileToPage(iid, targetPid)}
          onApplyTemplate={(name, applyMode) =>
            void store.applyCanvasTemplate(name, applyMode ? { mode: applyMode } : undefined)}
          onOpenSaveTemplate={() => {
            void store.refreshCanvasTemplates();
            store.saveCanvasTemplateDialogOpen = true;
          }}
          onRefreshTemplates={() => void store.refreshCanvasTemplates()}
          onCopied={(msg) => store.announce(msg)}
        />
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

  {#if store.contextDrawerOpen && store.projectMode === 'chat'}
    {#key store.contextKey}
      <ProjectContextDrawer
        opts={store.contextRequestOptions}
        threadId={store.contextThreadId}
        snapshot={store.contextSnapshot}
        loading={store.contextLoading}
        loadError={store.contextError}
        onRefresh={() => store.refreshContext()}
        onClose={() => { store.contextDrawerOpen = false; }}
      />
    {/key}
  {/if}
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
    {...sidebarLifecycle}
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
  canvasTemplates={store.canvasTemplates}
  hasSaveableCanvasTiles={store.hasSaveableCanvasTiles}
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
  canSettleThread={Boolean(activeSummary) && canTriage(activeLive)}
  threadSettled={activeSettled}
  onToggleSettle={toggleSettleActiveThread}
  onCompactThread={() => void store.compactActiveThread()}
  onExportThread={(fmt) => void store.exportActiveThread(fmt)}
  onIsolateWorktree={() => void store.isolateActiveThreadWorktree()}
  onToggleFilesDrawer={() => {
    store.toggleFilesDrawer();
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
  onApplyCanvasTemplate={(name) => void store.applyCanvasTemplate(name)}
  onOpenSaveCanvasTemplate={() => {
    void store.refreshCanvasTemplates();
    store.saveCanvasTemplateDialogOpen = true;
  }}
/>

<SaveCanvasTemplateDialog
  open={store.saveCanvasTemplateDialogOpen}
  tileCount={store.canvasTiles.filter((t) => t.ownerKind === 'model' && t.payload.kind === 'a2ui').length}
  pages={store.canvasPages}
  activePageId={store.activeCanvasPageId}
  existingTemplates={store.canvasTemplates}
  onClose={() => {
    store.saveCanvasTemplateDialogOpen = false;
  }}
  onSave={(input) => store.saveCanvasTemplate(input)}
/>

<AddProjectDialog
  open={addProjectDialogOpen}
  onClose={() => {
    addProjectDialogOpen = false;
  }}
  onBrowse={(path) => store.browseFsDirs(path)}
  onAdd={(input, instructions) => store.addProjectWorkspace(input, instructions)}
  onFetchAgents={(path) => store.loadAgentChoices(path)}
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
  initialTab={settingsInitialTab}
  authToken={store.authToken}
  authRequired={store.authRequired}
  theme={store.theme}
  preset={store.preset}
  customThemes={store.customThemes}
  customizationStyles={store.customizationStyles}
  customizationScripts={store.customizationScripts}
  customizationErrors={store.customizationErrors}
  permissionMode={store.permissionMode}
  workspaceName={store.workspaceName}
  plugins={store.plugins}
  pluginErrors={store.pluginErrors}
  untrustedItems={store.untrustedItems}
  extensionsSnapshot={store.extensionsSnapshot}
  extensionsLoading={store.extensionsLoading}
  extensionsError={store.extensionsError}
  extensionsBusyKey={store.extensionsBusyKey}
  onClose={() => {
    settingsDialogOpen = false;
  }}
  rememberToken={store.rememberAuthToken}
  autoSettleDays={store.autoSettleDays}
  sidebarLayout={store.sidebarLayout}
  onSidebarLayoutChange={(layout) => store.setSidebarLayout(layout)}
  onAutoSettleChange={(days) => store.setAutoSettleDays(days)}
  onPermissionModeChange={(mode) => void store.setPermissionMode(mode)}
  onSaveToken={(token, remember) => {
    store.setAuthToken(token, remember);
    void store.connect();
  }}
  onThemeChange={(choice) => store.setTheme(choice)}
  onPresetChange={(choice) => store.setPreset(choice)}
  onReloadPlugins={() => void store.reloadServerPlugins()}
  onRefreshExtensions={() => void store.loadExtensionsSnapshot()}
  onTogglePlugin={(name, enabled, scope) => void store.togglePluginEnabled(name, enabled, scope)}
  onToggleMcpServer={(name, enabled, scope) => void store.toggleMcpServerEnabled(name, enabled, scope)}
  onConnectMcpServer={(name, reconnect) => void store.connectMcp(name, reconnect)}
  onReconnectAllMcp={() => void store.reconnectAllMcp()}
  onTrustWorkspace={(scope) => void store.trustActiveWorkspace(scope)}
  onRevokeTrust={() => void store.revokeActiveWorkspaceTrust()}
/>

<div class="toast-stack" role="region" aria-label="Notifications">
  {#if store.toast}
    <div
      class="toast-banner toast-dismissible"
      role="group"
      data-tone={store.toast.tone}
      style:translate={toastDragY ? `0 ${toastDragY}px` : undefined}
      onmouseenter={() => store.pauseToastTimer()}
      onmouseleave={() => store.resumeToastTimer()}
      onfocusin={() => store.pauseToastTimer()}
      onfocusout={(e) => {
        if (!(e.currentTarget as HTMLElement).contains(e.relatedTarget as Node | null)) {
          store.resumeToastTimer();
        }
      }}
      onpointerdown={(e) => handleToastPointerDown('toast', e)}
      onpointermove={(e) => handleToastPointerMove('toast', e)}
      onpointerup={(e) => handleToastPointerEnd('toast', e)}
      onpointercancel={(e) => handleToastPointerEnd('toast', e, true)}
    >
      <Icon
        name={store.toast.tone === 'error'
          ? 'circle-x'
          : store.toast.tone === 'warning'
            ? 'triangle-alert'
            : 'info'}
        size={14}
      />
      <span class="toast-message">{store.toast.text}</span>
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
    <div
      class="toast-banner undo-banner"
      role="group"
      data-tone="info"
      style:translate={undoDragY ? `0 ${undoDragY}px` : undefined}
      onmouseenter={() => store.pauseUndoTimer()}
      onmouseleave={() => store.resumeUndoTimer()}
      onfocusin={() => store.pauseUndoTimer()}
      onfocusout={(e) => {
        if (!(e.currentTarget as HTMLElement).contains(e.relatedTarget as Node | null)) {
          store.resumeUndoTimer();
        }
      }}
      onpointerdown={(e) => handleToastPointerDown('undo', e)}
      onpointermove={(e) => handleToastPointerMove('undo', e)}
      onpointerup={(e) => handleToastPointerEnd('undo', e)}
      onpointercancel={(e) => handleToastPointerEnd('undo', e, true)}
    >
      <Icon name="layout-dashboard" size={14} />
      <span class="toast-message">Dismissed “{store.undoDismiss.title}”</span>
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
        onclick={() => store.dismissUndo()}
        aria-label="Dismiss undo prompt"
      >
        <Icon name="x" size={13} />
      </button>
    </div>
  {/if}
</div>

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
    padding-block: var(--sp-3) var(--sp-2);
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: var(--sp-4);
  }

  @container workspace (inline-size < 34rem) {
    .welcome-stage {
      padding-block: var(--sp-2) var(--sp-2);
      gap: var(--sp-3);
    }
  }

  @media (max-height: 46rem) {
    .welcome-stage {
      padding-block: var(--sp-2) var(--sp-2);
    }
  }

  .welcome-copy {
    display: flex;
    flex-direction: column;
    align-items: center;
    text-align: center;
  }

  .welcome-mark {
    inline-size: 2.25rem;
    block-size: 2.25rem;
    margin-block-end: var(--sp-2h);
    border-radius: var(--r-lg);
    background: var(--accent-surface);
    border: 1px solid var(--accent-border);
    color: var(--accent-text);
    display: grid;
    place-items: center;
    font-size: var(--text-sm);
    font-weight: 700;
  }

  .welcome-copy h2 {
    font-size: var(--text-xl);
    font-weight: 600;
    color: var(--text);
  }

  .welcome-copy p {
    margin: var(--sp-1) 0 0;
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
    inline-size: 100%;
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: var(--sp-2);
  }

  @container workspace (inline-size >= 40rem) {
    .starter-list {
      grid-template-columns: repeat(3, minmax(0, 1fr));
    }
  }

  .starter-row {
    inline-size: 100%;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    min-block-size: max(2.65rem, var(--target-size));
    padding: var(--sp-2) var(--sp-3);
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface);
    color: var(--text);
    font-size: var(--text-xs);
    line-height: 1.4;
    text-align: start;
    cursor: pointer;
    transition:
      background-color var(--dur-1) var(--ease-out),
      border-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out),
      scale var(--dur-1) var(--ease-out);
  }

  .starter-label {
    min-inline-size: 0;
  }

  .starter-enter {
    display: grid;
    place-items: center;
    flex-shrink: 0;
    color: var(--icon-muted);
    opacity: 0.72;
    transition:
      opacity var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  @media (hover: hover) {
    .starter-row:hover:not(:disabled) {
      background: var(--surface-raised);
      border-color: var(--border-strong);
    }

    .starter-row:hover:not(:disabled) .starter-enter {
      opacity: 1;
      color: var(--text);
    }
  }

  .starter-row:focus-visible .starter-enter {
    opacity: 1;
    color: var(--text);
  }

  .starter-row:active:not(:disabled) {
    background: var(--wash-press);
    border-color: var(--border-strong);
  }

  .starter-row:active:not(:disabled) .starter-enter {
    opacity: 1;
    color: var(--text);
  }

  @media (prefers-reduced-motion: no-preference) {
    .starter-row:active:not(:disabled) {
      scale: 0.99;
    }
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

  .jump-latest-btn {
    position: absolute;
    inset-inline: 0;
    margin-inline: auto;
    inline-size: fit-content;
    inset-block-end: var(--sp-1h);
    z-index: 6;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: var(--sp-1);
    min-inline-size: 2rem;
    min-block-size: 1.75rem;
    block-size: 1.75rem;
    padding-inline: var(--sp-2);
    border-radius: var(--r-full);
    border: 1px solid var(--border-faint);
    background: color-mix(in oklab, var(--surface-overlay) 82%, transparent);
    backdrop-filter: blur(8px);
    -webkit-backdrop-filter: blur(8px);
    color: var(--text-muted);
    font-size: var(--text-2xs);
    font-weight: 500;
    box-shadow: var(--shadow-float);
    cursor: pointer;
    transition:
      background-color var(--dur-1) var(--ease-out),
      border-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out),
      scale var(--dur-1) var(--ease-out);
  }

  @media (pointer: coarse) {
    .jump-latest-btn::after {
      content: '';
      position: absolute;
      inset-block: -8px;
      inset-inline: -6px;
    }
  }

  /* When the workspace has a right gutter outside --content-max, tuck the jump button
   * into the gutter so it never sits over transcript prose or code Copy buttons. */
  @container workspace (inline-size >= 48rem) {
    .jump-latest-btn {
      inset-inline-start: auto;
      inset-inline-end: max(var(--sp-2h), calc((100% - var(--content-max)) / 2 - 2.75rem));
      margin-inline: 0;
      inline-size: 2rem;
      block-size: 2rem;
      padding-inline: 0;
    }

    .jump-latest-label {
      display: none;
    }
  }

  /* Left-edge turn minimap scrubber (only shown when the left gutter has room). */
  .turn-minimap {
    display: none;
    scroll-target-group: auto;
  }

  @container workspace (inline-size >= 53rem) {
    .turn-minimap {
      position: absolute;
      inset-inline-start: max(var(--sp-2h), calc((100% - var(--content-max)) / 2 - 3.25rem));
      inset-block-start: 50%;
      translate: 0 -50%;
      z-index: 5;
      display: flex;
      flex-direction: column;
      align-items: flex-start;
      gap: 2px;
      max-block-size: 62%;
      overflow-y: auto;
      padding: var(--sp-1) var(--sp-1);
      scrollbar-width: none;
    }

    .turn-minimap::-webkit-scrollbar {
      display: none;
    }
  }

  .turn-tick {
    display: inline-flex;
    align-items: center;
    justify-content: flex-start;
    inline-size: 1.5rem;
    min-inline-size: 1.5rem;
    block-size: 0.75rem;
    min-block-size: 0.75rem;
    padding: 0 2px;
    border-radius: var(--r-xs);
    text-decoration: none;
    color: var(--icon-muted);
    transition: color var(--dur-1) var(--ease-out);
  }

  .turn-tick-bar {
    display: block;
    inline-size: 0.55rem;
    block-size: 2px;
    border-radius: var(--r-full);
    background: currentColor;
    opacity: 0.45;
    transition:
      inline-size var(--dur-1) var(--ease-out),
      opacity var(--dur-1) var(--ease-out),
      background-color var(--dur-1) var(--ease-out);
  }

  .turn-tick:is(:target-current, .target-current) .turn-tick-bar {
    inline-size: 1.1rem;
    opacity: 1;
    background: var(--accent);
  }

  @media (hover: hover) {
    .turn-tick:hover .turn-tick-bar {
      inline-size: 1rem;
      opacity: 0.9;
      background: var(--text);
    }

    .turn-tick:is(:target-current, .target-current):hover .turn-tick-bar {
      inline-size: 1.15rem;
      background: var(--accent);
    }
  }

  .turn-tick:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: 1px;
  }

  .turn-tick:focus-visible .turn-tick-bar {
    inline-size: 1.1rem;
    opacity: 1;
  }

  .timeline-row-anchor:focus {
    outline: none;
  }

  /* Never show jump-to-latest over a composer autocomplete/menu popover or while keyboard is up. */
  :global(.workspace-column:has(.slash-popover, [popover]:popover-open)) .jump-latest-btn,
  :global(:root[data-keyboard-open='true']) .jump-latest-btn,
  :global(:root[data-vv-pinned='true']) .jump-latest-btn {
    display: none;
  }

  @media (hover: hover) {
    .jump-latest-btn:hover {
      background: var(--surface-raised);
      border-color: var(--border);
      color: var(--text);
    }
  }

  .jump-latest-btn:active {
    background: var(--wash-press);
    border-color: var(--border-strong);
  }

  @media (prefers-reduced-motion: no-preference) {
    .jump-latest-btn:active {
      scale: 0.94;
    }
  }

  .toast-stack {
    position: fixed;
    inset-inline: max(var(--sp-3), env(safe-area-inset-left, 0px))
      max(var(--sp-3), env(safe-area-inset-right, 0px));
    inset-block-start: calc(
      var(--vv-top, 0px) + env(safe-area-inset-top, 0px) + var(--h-topbar) + var(--sp-2)
    );
    inset-block-end: auto;
    z-index: 40;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: var(--sp-2);
    pointer-events: none;
  }

  @media (max-width: 59.999rem) {
    :global(:root[data-vv-cramped='true']) .toast-stack {
      inset-block-start: calc(var(--vv-top, 0px) + env(safe-area-inset-top, 0px) + var(--sp-2));
    }
  }

  @media (min-width: 60rem) {
    .toast-stack {
      inset-inline: auto max(var(--sp-4), env(safe-area-inset-right, 0px));
      inset-block-start: auto;
      inset-block-end: max(var(--sp-4), env(safe-area-inset-bottom, 0px));
      align-items: flex-end;
    }
  }

  .toast-banner {
    pointer-events: auto;
    display: inline-flex;
    align-items: center;
    gap: var(--sp-2);
    max-inline-size: min(24rem, 100%);
    padding: var(--sp-2) var(--sp-2) var(--sp-2) var(--sp-3);
    border-radius: var(--r-lg);
    border: 1px solid var(--border);
    background: var(--surface-overlay);
    color: var(--text);
    font-size: var(--text-xs);
    box-shadow: var(--shadow-pop);
    touch-action: pan-x;
  }

  .toast-banner.toast-dismissible {
    cursor: pointer;
  }

  .toast-message {
    min-inline-size: 0;
    overflow-wrap: anywhere;
  }

  @media (prefers-reduced-motion: no-preference) {
    .toast-banner {
      transition:
        opacity var(--dur-2) var(--ease-out),
        translate var(--dur-2) var(--ease-out);
    }

    @starting-style {
      .toast-banner {
        opacity: 0;
        translate: 0 -6px;
      }
    }
  }

  @media (prefers-reduced-motion: no-preference) and (min-width: 60rem) {
    @starting-style {
      .toast-banner {
        opacity: 0;
        translate: 0 6px;
      }
    }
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

  @media (min-width: 56rem) and (max-width: 59.999rem) {
    .app-shell[data-stage-open='false'] .collapsed-project-rail {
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

  .rail-pill[data-active='true'] {
    background: var(--accent-surface);
    border-color: var(--accent-border);
    color: var(--accent-text);
  }

  @media (hover: hover) {
    .rail-pill:hover {
      background: var(--accent-surface);
      border-color: var(--accent-border);
      color: var(--accent-text);
    }
  }

  .rail-pill:active {
    background: var(--wash-press);
    border-color: var(--border-strong);
    color: var(--text);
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

  @media (hover: hover) {
    .promoted-pill:hover:not(.retired) {
      border-color: var(--accent);
      background: color-mix(in srgb, var(--accent) 8%, var(--surface));
    }
  }

  .promoted-pill:active:not(.retired) {
    border-color: var(--accent);
    background: var(--wash-press);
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

  .undo-action-btn:active {
    background: var(--wash-press);
  }
</style>
