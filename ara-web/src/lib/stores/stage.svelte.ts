import type { AGUIRequestOptions } from '../agui';
import { CANVAS_SPLIT_MAX, CANVAS_SPLIT_MIN } from '../canvasSplit';
import { isPageVisible } from './browserLifecycle';
import type { CanvasActivityEvent, CanvasCommitValue, CanvasPresenceEvent } from '../types';
import type { CanvasActivityEntry } from './canvasCoDrive';
import { CanvasConfirmationState } from './canvasConfirmation.svelte';
import { CanvasPresenceState } from './canvasPresence.svelte';
import { readStoredStageSplitRatio, STAGE_SPLIT_STORAGE_KEY, writeLocalPreference } from './preferences';
import type { ThreadStore } from './thread.svelte';

interface CanvasStagePort {
  isForeground(projectId: string, threadId: string): boolean;
  isConnected(): boolean;
  activeThread(): ThreadStore;
  ensureThread(projectId: string, threadId: string): ThreadStore;
  requestOptions(projectId: string): AGUIRequestOptions;
  resyncThreadSurfaces(projectId: string, threadId: string): Promise<void>;
  refreshCanvasTemplates(): Promise<void>;
  applyCanvasTemplate(name: string, opts?: { onlyIfPristine?: boolean }): Promise<void>;
  onConfirmationExpired?(): void;
}

const ACTIVITY_LINGER_MS = 2600;
/** Same breakpoint as App.svelte's side-by-side split (`>= 58rem` / 928px workspace width). */
const COMPACT_CANVAS_MAX_PX = 928;

type CallActivity = Record<string, CanvasActivityEntry>;
/** Tool activity per thread → instance → `callId`, so concurrent threads/forks/calls never collide. */
type ActivityIndex = Record<string, Record<string, CallActivity>>;

function threadActivityKey(projectId: string, threadId: string): string {
  return JSON.stringify([projectId, threadId]);
}

function representativeActivity(calls: CallActivity): CanvasActivityEntry | undefined {
  let best: CanvasActivityEntry | undefined;
  for (const entry of Object.values(calls)) {
    const running = entry.phase === 'running';
    const bestRunning = best?.phase === 'running';
    if (!best || (running && !bestRunning) || (running === bestRunning && entry.updatedAtMs >= best.updatedAtMs)) {
      best = entry;
    }
  }
  return best;
}

function isCompactCanvasViewport(): boolean {
  return typeof window !== 'undefined' && window.innerWidth < COMPACT_CANVAS_MAX_PX;
}

export class CanvasStageState {
  stageOpen = $state(false);
  stageUserCollapsed = $state(false);
  stageFocusedId = $state<string | null>(null);
  stageHighlightedId = $state<string | null>(null);
  stageMobileTab = $state<'chat' | 'canvas'>('chat');
  stageSplitRatio = $state<number>(readStoredStageSplitRatio());
  webLayout = $state<'chat-first' | 'canvas-first'>('chat-first');
  defaultCanvasTemplate = $state<string | null>(null);
  followAgent = $state(true);
  copilotOpen = $state(true);
  canvasActivity = $state.raw<ActivityIndex>({});
  readonly presence = new CanvasPresenceState();
  readonly confirmations: CanvasConfirmationState;
  webLayoutUserSet = false;
  private highlightTimer: number | null = null;
  private canvasActivityTimers = new Map<string, number>();

  constructor(private readonly port: CanvasStagePort) {
    this.confirmations = new CanvasConfirmationState(() => port.onConfirmationExpired?.());
  }

  /** Foreground thread's tool activity per tile (a running call wins over finished ones). */
  get canvasActivityByInstance(): Record<string, CanvasActivityEntry> {
    const thread = this.port.activeThread();
    const byInstance = this.canvasActivity[threadActivityKey(thread.projectId, thread.id)] ?? {};
    const out: Record<string, CanvasActivityEntry> = {};
    for (const [instanceId, calls] of Object.entries(byInstance)) {
      const entry = representativeActivity(calls);
      if (entry) out[instanceId] = entry;
    }
    return out;
  }

  private setActivity(tkey: string, instanceId: string, callId: string, entry: CanvasActivityEntry | null) {
    const byInstance = { ...this.canvasActivity[tkey] };
    const calls = { ...byInstance[instanceId] };
    if (entry) calls[callId] = entry;
    else delete calls[callId];
    if (Object.keys(calls).length > 0) byInstance[instanceId] = calls;
    else delete byInstance[instanceId];
    const next = { ...this.canvasActivity };
    if (Object.keys(byInstance).length > 0) next[tkey] = byInstance;
    else delete next[tkey];
    this.canvasActivity = next;
  }

  handleCanvasCommit(
    projectId: string,
    threadId: string,
    commit: CanvasCommitValue,
    status: 'applied' | 'duplicate' | 'gap',
  ) {
    if (status === 'gap') {
      void this.port.resyncThreadSurfaces(projectId, threadId);
    }
    const isActive = this.port.isForeground(projectId, threadId);
    const thread = this.port.ensureThread(projectId, threadId);
    this.confirmations.clearIfSurfaceGone(projectId, threadId, thread.surfacesById);

    // Keep active page synchronized with explicit revealPageId or valid page list.
    const validPageIds = new Set(thread.canvasPages.map((p) => p.id));
    if (isActive && commit.revealPageId && validPageIds.has(commit.revealPageId)) {
      thread.activeCanvasPageId = commit.revealPageId;
      if (thread.canvasUnreadByPage[commit.revealPageId]) {
        const nextUnread = { ...thread.canvasUnreadByPage };
        delete nextUnread[commit.revealPageId];
        thread.canvasUnreadByPage = nextUnread;
      }
    } else if (!validPageIds.has(thread.activeCanvasPageId)) {
      thread.activeCanvasPageId = thread.canvasPages[0]?.id ?? 'main';
    } else if (commit.op === 'render' || commit.op === 'update' || commit.op === 'promote') {
      const touchedPages = new Set<string>();
      if (commit.surface?.placement === 'canvas' && commit.surface.pageId) {
        touchedPages.add(commit.surface.pageId);
      }
      for (const s of commit.surfaces ?? []) {
        if (s.placement === 'canvas' && s.pageId) touchedPages.add(s.pageId);
      }
      let nextUnread: Record<string, number> | null = null;
      for (const pid of touchedPages) {
        if (pid !== thread.resolvedActiveCanvasPageId && validPageIds.has(pid)) {
          if (!nextUnread) nextUnread = { ...thread.canvasUnreadByPage };
          nextUnread[pid] = (nextUnread[pid] ?? 0) + 1;
        }
      }
      if (nextUnread) thread.canvasUnreadByPage = nextUnread;
    }

    if (!isActive) return;
    const tileCount = thread.canvasTiles.length;
    const hasMultiplePages = thread.canvasPages.length > 1;

    if (tileCount === 0 && !hasMultiplePages) {
      this.stageOpen = false;
      this.stageFocusedId = null;
      this.stageMobileTab = 'chat';
      thread.canvasUnreadCount = 0;
      return;
    }

    if (this.stageFocusedId && !thread.canvasTiles.some((t) => t.instanceId === this.stageFocusedId)) {
      this.stageFocusedId = null;
    }

    if (commit.revealHint === 'user') {
      this.stageOpen = true;
      this.stageUserCollapsed = false;
      this.stageMobileTab = 'canvas';
      thread.canvasUnreadCount = 0;
      return;
    }

    if (commit.revealHint === 'auto') {
      const hasDraft = Boolean(this.port.activeThread().composerDraft.trim());
      if (!this.stageOpen && !this.stageUserCollapsed && !hasDraft) {
        this.stageOpen = true;
        if (this.stageMobileTab !== 'canvas') thread.canvasUnreadCount += 1;
      } else if (!this.stageOpen || this.stageMobileTab !== 'canvas') {
        thread.canvasUnreadCount += 1;
      }
      return;
    }

    if (commit.op === 'update' && (!this.stageOpen || this.stageMobileTab !== 'canvas')) {
      thread.canvasUnreadCount += 1;
    }
  }

  openStage(focusInstanceId?: string | null) {
    this.stageOpen = true;
    this.stageUserCollapsed = false;
    this.stageMobileTab = 'canvas';
    this.port.activeThread().canvasUnreadCount = 0;
    if (focusInstanceId) {
      this.highlightCanvasTile(focusInstanceId);
    }
    this.reportCanvasPresence();
    void this.port.refreshCanvasTemplates();
  }

  closeStage() {
    this.reportCanvasPresence({ leaving: true });
    this.stageOpen = false;
    this.stageUserCollapsed = true;
    this.stageFocusedId = null;
    this.stageMobileTab = 'chat';
    this.port.activeThread().canvasUnreadCount = 0;
  }

  toggleStage() {
    if (this.stageOpen) this.closeStage();
    else this.openStage();
  }

  setStageMobileTab(tab: 'chat' | 'canvas') {
    this.stageMobileTab = tab;
    if (tab === 'canvas') {
      this.stageOpen = true;
      this.stageUserCollapsed = false;
      this.port.activeThread().canvasUnreadCount = 0;
      this.reportCanvasPresence();
    }
  }

  setStageSplitRatio(ratio: number, persist = true) {
    const clamped = Math.max(CANVAS_SPLIT_MIN, Math.min(CANVAS_SPLIT_MAX, ratio));
    this.stageSplitRatio = clamped;
    if (!persist) return;
    writeLocalPreference(STAGE_SPLIT_STORAGE_KEY, String(clamped));
  }

  focusCanvasTile(instanceId: string | null) {
    this.stageFocusedId = instanceId;
    this.reportCanvasPresence();
  }

  private reportCanvasPresence(opts: { leaving?: boolean; thread?: ThreadStore; unfocused?: boolean } = {}) {
    if (opts.leaving) this.presence.stopHeartbeat();
    if (!this.port.isConnected()) return;
    const thread = opts.thread ?? this.port.activeThread();
    if (!thread?.id) return;
    void this.presence.report(this.port.requestOptions(thread.projectId), thread.id, {
      activePageId: thread.activeCanvasPageId || 'main',
      focusedInstanceId: opts.leaving || opts.unfocused ? null : this.stageFocusedId,
      leaving: opts.leaving,
    });
    if (!opts.leaving && this.stageOpen) this.presence.startHeartbeat(() => this.presenceHeartbeat());
  }

  /** 15s lease renewal; stops itself once Canvas is hidden, the page is backgrounded, or we disconnect. */
  private presenceHeartbeat() {
    if (!this.stageOpen || !this.port.isConnected() || !isPageVisible()) {
      this.presence.stopHeartbeat();
      return;
    }
    this.reportCanvasPresence();
  }

  /** Page hidden / unloading: leave presence now (the heartbeat would otherwise lapse silently). */
  pausePresence() {
    if (this.presence.heartbeatActive || this.stageOpen) this.reportCanvasPresence({ leaving: true });
  }

  /**
   * Reconcile presence with Canvas visibility (page visible again, (re)connected, or the foreground
   * thread settled): announce while open, otherwise leave if a heartbeat was still running.
   */
  syncPresence() {
    if (this.stageOpen) this.reportCanvasPresence();
    else if (this.presence.heartbeatActive) this.reportCanvasPresence({ leaving: true });
  }

  /**
   * Foreground thread is changing: leave the old thread's presence, drop its confirmation, and
   * immediately report presence for the new thread when Canvas is visible.
   */
  onThreadSwitch(previous: ThreadStore | null | undefined, nextProjectId: string, nextThreadId: string) {
    if (previous && (previous.projectId !== nextProjectId || previous.id !== nextThreadId)) {
      this.reportCanvasPresence({ leaving: true, thread: previous });
      if (this.stageOpen) {
        this.reportCanvasPresence({ thread: this.port.ensureThread(nextProjectId, nextThreadId), unfocused: true });
      }
    }
    this.confirmations.clearUnlessThread(nextProjectId, nextThreadId);
  }

  toggleFollowAgent() {
    this.followAgent = !this.followAgent;
  }

  toggleCopilot() {
    this.copilotOpen = !this.copilotOpen;
  }

  toggleWebLayout(opts: { compactViewport?: boolean } = {}) {
    this.webLayoutUserSet = true;
    this.webLayout = this.webLayout === 'canvas-first' ? 'chat-first' : 'canvas-first';
    if (this.webLayout === 'canvas-first') {
      this.stageOpen = true;
      this.stageUserCollapsed = false;
      // On compact viewports the copilot is a modal sheet; never let it cover the Canvas on entry.
      if (opts.compactViewport ?? isCompactCanvasViewport()) this.copilotOpen = false;
      this.reportCanvasPresence();
      void this.ensureDefaultCanvasApplied();
    }
  }

  async ensureDefaultCanvasApplied() {
    const tpl = this.defaultCanvasTemplate;
    if (!tpl || !this.port.isConnected()) return;
    const thread = this.port.activeThread();
    if (thread.canvasTiles.length > 0) return;
    try {
      // The server re-checks pristineness atomically so a racing tab/agent render is never replaced.
      await this.port.applyCanvasTemplate(tpl, { onlyIfPristine: true });
    } catch {
      // Template may not exist in this workspace; leave Canvas empty cleanly.
    }
  }

  handleCanvasActivity(
    projectId: string,
    threadId: string,
    act: CanvasActivityEvent,
  ) {
    if (!act || typeof act.instanceId !== 'string' || typeof act.callId !== 'string') return;
    const isActive = this.port.isForeground(projectId, threadId);
    const tkey = threadActivityKey(projectId, threadId);
    const entry: CanvasActivityEntry = { ...act, threadId, updatedAtMs: Date.now() };
    this.setActivity(tkey, act.instanceId, act.callId, entry);
    const timerKey = JSON.stringify([projectId, threadId, act.instanceId, act.callId]);
    const prevTimer = this.canvasActivityTimers.get(timerKey);
    if (prevTimer !== undefined) {
      window.clearTimeout(prevTimer);
      this.canvasActivityTimers.delete(timerKey);
    }
    // `completed` / `failed` / `cancelled` all end the running indicator, then linger briefly.
    if (act.phase !== 'running') {
      const timer = window.setTimeout(() => {
        this.canvasActivityTimers.delete(timerKey);
        if (this.canvasActivity[tkey]?.[act.instanceId]?.[act.callId] === entry) {
          this.setActivity(tkey, act.instanceId, act.callId, null);
        }
      }, ACTIVITY_LINGER_MS);
      this.canvasActivityTimers.set(timerKey, timer);
    }
    if (isActive && act.actor === 'model' && act.phase === 'running') {
      if (this.followAgent && act.pageId) {
        const thread = this.port.activeThread();
        if (thread.canvasPages.some((p) => p.id === act.pageId)) {
          thread.activeCanvasPageId = act.pageId;
        }
      }
      this.highlightCanvasTile(act.instanceId);
    }
  }

  handleCanvasPresence(projectId: string, threadId: string, ev: CanvasPresenceEvent) {
    this.presence.handleEvent(projectId, threadId, ev);
  }

  highlightCanvasTile(instanceId: string) {
    this.stageHighlightedId = instanceId;
    if (this.highlightTimer !== null) window.clearTimeout(this.highlightTimer);
    this.highlightTimer = window.setTimeout(() => {
      this.stageHighlightedId = null;
      this.highlightTimer = null;
    }, 1800);
  }

  jumpToCanvasTile(instanceId: string) {
    const rec = this.port.activeThread().surfacesById[instanceId];
    if (rec?.pageId) {
      this.selectCanvasPage(rec.pageId);
    }
    this.openStage(instanceId);
  }

  selectCanvasPage(pageId: string) {
    const thread = this.port.activeThread();
    if (!thread.canvasPages.some((p) => p.id === pageId)) return;
    thread.activeCanvasPageId = pageId;
    if (thread.canvasUnreadByPage[pageId]) {
      const next = { ...thread.canvasUnreadByPage };
      delete next[pageId];
      thread.canvasUnreadByPage = next;
    }
    if (this.stageFocusedId) {
      const focused = thread.surfacesById[this.stageFocusedId];
      if (!focused || focused.pageId !== pageId) {
        this.stageFocusedId = null;
      }
    }
    this.reportCanvasPresence();
  }

  dispose() {
    if (this.stageOpen) this.reportCanvasPresence({ leaving: true });
    for (const timer of this.canvasActivityTimers.values()) window.clearTimeout(timer);
    this.canvasActivityTimers.clear();
    this.canvasActivity = {};
    this.confirmations.clear();
    this.presence.clear();
    if (this.highlightTimer !== null) window.clearTimeout(this.highlightTimer);
    this.highlightTimer = null;
    this.stageHighlightedId = null;
  }
}
