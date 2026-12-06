import { postCanvasPresence, type AGUIRequestOptions } from '../agui';
import { CANVAS_SPLIT_MAX, CANVAS_SPLIT_MIN } from '../canvasSplit';
import type { CanvasActivityEvent, CanvasCommitValue } from '../types';
import type { CanvasActivityEntry } from './canvasCoDrive';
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
  applyCanvasTemplate(name: string): Promise<void>;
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
  canvasActivityByInstance = $state<Record<string, CanvasActivityEntry>>({});
  webLayoutUserSet = false;
  private highlightTimer: number | null = null;
  private canvasActivityTimers = new Map<string, number>();

  constructor(private readonly port: CanvasStagePort) {}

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
    void this.port.refreshCanvasTemplates();
  }

  closeStage() {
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

  private reportCanvasPresence() {
    if (!this.port.isConnected()) return;
    const thread = this.port.activeThread();
    if (!thread?.id) return;
    void postCanvasPresence(this.port.requestOptions(thread.projectId), thread.id, {
      activePageId: thread.activeCanvasPageId || 'main',
      focusedInstanceId: this.stageFocusedId,
    }).catch(() => {});
  }

  toggleFollowAgent() {
    this.followAgent = !this.followAgent;
  }

  toggleCopilot() {
    this.copilotOpen = !this.copilotOpen;
  }

  toggleWebLayout() {
    this.webLayoutUserSet = true;
    this.webLayout = this.webLayout === 'canvas-first' ? 'chat-first' : 'canvas-first';
    if (this.webLayout === 'canvas-first') {
      this.stageOpen = true;
      this.stageUserCollapsed = false;
      void this.ensureDefaultCanvasApplied();
    }
  }

  async ensureDefaultCanvasApplied() {
    const tpl = this.defaultCanvasTemplate;
    if (!tpl || !this.port.isConnected()) return;
    const thread = this.port.activeThread();
    if (thread.canvasTiles.length > 0) return;
    try {
      await this.port.applyCanvasTemplate(tpl);
    } catch {
      // Template may not exist in this workspace; leave Canvas empty cleanly.
    }
  }

  handleCanvasActivity(
    projectId: string,
    threadId: string,
    act: CanvasActivityEvent,
  ) {
    const isActive = this.port.isForeground(projectId, threadId);
    const entry: CanvasActivityEntry = { ...act, updatedAtMs: Date.now() };
    this.canvasActivityByInstance = {
      ...this.canvasActivityByInstance,
      [act.instanceId]: entry,
    };
    const prevTimer = this.canvasActivityTimers.get(act.instanceId);
    if (prevTimer !== undefined) {
      window.clearTimeout(prevTimer);
      this.canvasActivityTimers.delete(act.instanceId);
    }
    if (act.phase !== 'running') {
      const timer = window.setTimeout(() => {
        const next = { ...this.canvasActivityByInstance };
        if (next[act.instanceId]?.callId === act.callId) {
          delete next[act.instanceId];
          this.canvasActivityByInstance = next;
        }
        this.canvasActivityTimers.delete(act.instanceId);
      }, 2600);
      this.canvasActivityTimers.set(act.instanceId, timer);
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
    for (const timer of this.canvasActivityTimers.values()) window.clearTimeout(timer);
    this.canvasActivityTimers.clear();
    this.canvasActivityByInstance = {};
    if (this.highlightTimer !== null) window.clearTimeout(this.highlightTimer);
    this.highlightTimer = null;
    this.stageHighlightedId = null;
  }
}
