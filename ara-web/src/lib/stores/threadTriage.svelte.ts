import { patchSession, UnauthorizedError, type AGUIRequestOptions } from '../agui';
import { buildSidebarModel, hasUnseenCompletion, inboxOrder, nextLifecycleDeadline, nextThreadKey, wokeAt, type SidebarLayout } from '../threadLifecycle';
import type { SessionSummary, ThreadStatus } from '../types';
import { AUTO_SETTLE_STORAGE_KEY, SIDEBAR_LAYOUT_STORAGE_KEY, readStoredAutoSettleDays, readStoredSidebarLayout, writeLocalPreference } from './preferences';
import { threadKey } from './threadRegistry.svelte';

const LIFECYCLE_UNDO_MS = 5000;

interface ThreadTriagePort {
  activeProjectId(): string;
  activeThreadId(): string;
  getProjectSessions(): Record<string, SessionSummary[]>;
  sidebarProjectIds(): string[];
  getThreadStatus(projectId: string, threadId: string): ThreadStatus;
  sessionSummary(projectId: string, sessionId: string): SessionSummary | undefined;
  upsertProjectSession(projectId: string, summary: SessionSummary, options: { preserveLocalTitle: boolean }): void;
  pendingCreate(projectId: string, sessionId: string): Promise<void> | undefined;
  hasLocalSession(key: string): boolean;
  requestOptions(projectId: string): AGUIRequestOptions;
  requireAuth(): void;
  showToast(text: string, tone: 'error'): void;
  refreshSessions(projectId: string): Promise<void>;
  startNewThread(projectId: string): Promise<string>;
  selectThread(projectId: string, sessionId: string): Promise<void>;
  announce(text: string): void;
}

export class ThreadTriage {
  autoSettleDays = $state<number | null>(readStoredAutoSettleDays());
  sidebarLayout = $state<SidebarLayout>(readStoredSidebarLayout());
  lifecycleNow = $state(Date.now());
  /** The last settle/snooze, offered as Undo in the sidebar for a few seconds. */
  lifecycleUndo = $state<{ id: number; label: string; run: () => void } | null>(null);
  private lifecycleUndoSeq = 0;
  private lifecycleUndoTimer: ReturnType<typeof setTimeout> | null = null;
  private lifecycleClockTimer: ReturnType<typeof setTimeout> | null = null;
  private visitInFlight = new Set<string>();
  /** A thread the user marked unread while it was open: do not re-mark it visited until they leave. */
  private keepUnreadKey: string | null = null;

  constructor(private readonly port: ThreadTriagePort) {}

  onThreadSelected(projectId: string, threadId: string) {
    if (this.keepUnreadKey !== threadKey(projectId, threadId)) this.keepUnreadKey = null;
  }

  setSidebarLayout(layout: SidebarLayout) {
    this.sidebarLayout = layout;
    writeLocalPreference(SIDEBAR_LAYOUT_STORAGE_KEY, layout);
  }

  setAutoSettleDays(days: number | null) {
    this.autoSettleDays = days;
    writeLocalPreference(AUTO_SETTLE_STORAGE_KEY, days === null ? 'off' : String(days));
  }

  /** Keep `lifecycleNow` fresh: every minute, and exactly when the next snooze ends. */
  startLifecycleClock(): () => void {
    const schedule = () => {
      const now = Date.now();
      const all = Object.values(this.port.getProjectSessions()).flat();
      const deadline = nextLifecycleDeadline(all, now);
      const delay = Math.min(60_000, deadline === null ? 60_000 : Math.max(250, deadline - now + 50));
      this.lifecycleClockTimer = setTimeout(() => {
        this.lifecycleNow = Date.now();
        schedule();
      }, delay);
    };
    schedule();
    return () => {
      if (this.lifecycleClockTimer !== null) clearTimeout(this.lifecycleClockTimer);
      this.lifecycleClockTimer = null;
    };
  }

  private offerLifecycleUndo(label: string, run: () => void) {
    if (this.lifecycleUndoTimer !== null) clearTimeout(this.lifecycleUndoTimer);
    const id = ++this.lifecycleUndoSeq;
    this.lifecycleUndo = { id, label, run };
    this.lifecycleUndoTimer = setTimeout(() => {
      if (this.lifecycleUndo?.id === id) this.lifecycleUndo = null;
    }, LIFECYCLE_UNDO_MS);
  }

  runLifecycleUndo() {
    const pending = this.lifecycleUndo;
    this.lifecycleUndo = null;
    pending?.run();
  }

  /** Apply a lifecycle change locally at once, then persist it; a failure reloads the truth. */
  private async patchLifecycle(
    projectId: string,
    sessionId: string,
    optimistic: Partial<SessionSummary>,
    patch: Parameters<typeof patchSession>[2],
  ): Promise<boolean> {
    const current = this.port.sessionSummary(projectId, sessionId);
    if (current) this.port.upsertProjectSession(projectId, { ...current, ...optimistic }, { preserveLocalTitle: true });
    this.lifecycleNow = Date.now();
    try {
      await this.port.pendingCreate(projectId, sessionId);
      const updated = await patchSession(this.port.requestOptions(projectId), sessionId, patch);
      this.port.upsertProjectSession(projectId, updated, { preserveLocalTitle: true });
      return true;
    } catch (err) {
      if (err instanceof UnauthorizedError) this.port.requireAuth();
      else this.port.showToast(err instanceof Error ? err.message : String(err), 'error');
      void this.port.refreshSessions(projectId);
      return false;
    }
  }

  /** When the open thread is about to leave the inbox, move on to the next one below it. */
  private advanceFromLeavingThread(projectId: string, sessionId: string) {
    if (projectId !== this.port.activeProjectId() || sessionId !== this.port.activeThreadId()) return;
    const projectIds = this.port.sidebarProjectIds();
    const model = buildSidebarModel({
      projectIds,
      projectSessions: this.port.getProjectSessions(),
      getStatus: (pid, tid) => this.port.getThreadStatus(pid, tid),
      nowMs: Date.now(),
      autoSettleDays: this.autoSettleDays,
      layout: this.sidebarLayout,
    });
    const next = nextThreadKey(
      inboxOrder(model, projectIds, this.sidebarLayout),
      threadKey(projectId, sessionId),
    );
    if (next === null) {
      void this.port.startNewThread(projectId);
      return;
    }
    const sep = next.indexOf(':');
    void this.port.selectThread(next.slice(0, sep), next.slice(sep + 1));
  }

  async settleThread(sessionId: string, projectId = this.port.activeProjectId()) {
    const before = this.port.sessionSummary(projectId, sessionId);
    // Leave first, while the thread still has its place in the list to step on from.
    this.advanceFromLeavingThread(projectId, sessionId);
    const now = new Date().toISOString();
    const ok = await this.patchLifecycle(
      projectId,
      sessionId,
      { settled: true, settled_at: before?.settled_at ?? now, snoozed_until: null, last_visited_at: now },
      { settled: true },
    );
    if (!ok) return;
    this.port.announce('Thread settled');
    this.offerLifecycleUndo('Settled', () => {
      const until = before?.snoozed_until ?? null;
      if (until && Date.parse(until) > Date.now()) void this.snoozeThread(sessionId, until, projectId, { quiet: true });
      else void this.unsettleThread(sessionId, projectId);
    });
  }

  async unsettleThread(sessionId: string, projectId = this.port.activeProjectId()) {
    const now = new Date().toISOString();
    const ok = await this.patchLifecycle(
      projectId,
      sessionId,
      { settled: false, settled_at: null, unsettled_at: now },
      { settled: false },
    );
    if (ok) this.port.announce('Thread back in the inbox');
  }

  async snoozeThread(
    sessionId: string,
    until: string,
    projectId = this.port.activeProjectId(),
    opts?: { quiet?: boolean },
  ) {
    const before = this.port.sessionSummary(projectId, sessionId);
    if (!opts?.quiet) this.advanceFromLeavingThread(projectId, sessionId);
    const ok = await this.patchLifecycle(
      projectId,
      sessionId,
      { snoozed_until: until, settled: false, settled_at: null, last_visited_at: new Date().toISOString() },
      { snoozed_until: until },
    );
    if (!ok || opts?.quiet) return;
    this.port.announce('Thread snoozed');
    this.offerLifecycleUndo('Snoozed', () => {
      if (before?.settled) void this.settleThread(sessionId, projectId);
      else void this.wakeThread(sessionId, projectId);
    });
  }

  async wakeThread(sessionId: string, projectId = this.port.activeProjectId()) {
    const ok = await this.patchLifecycle(projectId, sessionId, { snoozed_until: null }, { snoozed_until: null });
    if (ok) this.port.announce('Thread woken');
  }

  async markThreadUnread(sessionId: string, projectId = this.port.activeProjectId()) {
    const key = threadKey(projectId, sessionId);
    if (projectId === this.port.activeProjectId() && sessionId === this.port.activeThreadId()) this.keepUnreadKey = key;
    await this.patchLifecycle(projectId, sessionId, { last_visited_at: null }, { unread: true });
  }

  /** Record that the user has seen a thread's latest result (clears Done / Failed / Woke). */
  async markThreadVisited(sessionId: string, projectId = this.port.activeProjectId()) {
    const key = threadKey(projectId, sessionId);
    const summary = this.port.sessionSummary(projectId, sessionId);
    if (!summary || this.visitInFlight.has(key)) return;
    if (!hasUnseenCompletion(summary) && wokeAt(summary, Date.now()) === null) return;
    if (this.port.hasLocalSession(key)) return;
    this.visitInFlight.add(key);
    try {
      await this.patchLifecycle(
        projectId,
        sessionId,
        { last_visited_at: new Date().toISOString() },
        { visited: true },
      );
    } finally {
      this.visitInFlight.delete(key);
    }
  }

  /** The open thread counts as seen while the page is visible and focused. */
  syncActiveThreadVisit() {
    if (typeof document === 'undefined') return;
    if (document.visibilityState !== 'visible' || !document.hasFocus()) return;
    const projectId = this.port.activeProjectId();
    const sessionId = this.port.activeThreadId();
    if (this.keepUnreadKey === threadKey(projectId, sessionId)) return;
    if (this.port.getThreadStatus(projectId, sessionId) === 'running') return;
    void this.markThreadVisited(sessionId, projectId);
  }
}
