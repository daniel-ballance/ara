import { isCanvasCommitValue } from '@ara/ui/protocol/canvas';
import { ASK_USER_EVENT_NAME, ASK_USER_RESOLVED_EVENT_NAME, CANVAS_COMMIT_EVENT_NAME, QUEUE_UPDATED_EVENT_NAME, STEER_DELIVERED_EVENT_NAME, THREAD_STATUS_EVENT_NAME, USER_SUBMITTED_EVENT_NAME } from '../protocol';
import { parseWireUserContent } from '../attachments';
import {
  applyAguiEvent,
  applyCanvasCommit,
  defaultMakeId,
  hydrateCanvasProjection,
  parseSurfaceActionPrompt,
  recordWireEvent,
  settleInFlightItems,
  type CanvasSliceState,
  type ReducerState,
} from './reducer';
import type {
  AGUIEvent,
  AskUserPrompt,
  CanvasCommitValue,
  CanvasLayout,
  CanvasPage,
  InterruptPrompt,
  PermissionMode,
  QueuedPrompt,
  ReasoningEffort,
  StatusChip,
  SurfaceRecord,
  ThreadSnapshotResponse,
  ThreadStatus,
  ThreadSurfacesProjection,
  TranscriptItem,
  UsageTotals,
  UserAttachmentPreview,
  UserContentPart,
  WireMessage,
} from '../types';

export class ThreadStore implements ReducerState, CanvasSliceState {
  readonly id: string;
  readonly projectId: string;

  items = $state<TranscriptItem[]>([]);
  canvasRev = $state(0);
  canvasNeedsResync = $state(false);
  canvasDraftBaselines = $state<CanvasSliceState["canvasDraftBaselines"]>({});
  canvasDraftDirty = $state<CanvasSliceState["canvasDraftDirty"]>({});
  canvasLayout = $state<CanvasLayout>({
    order: [],
    pages: [{ id: 'main', title: 'Main', order: [] }],
    layoutRev: 0,
    userArranged: false,
  });
  surfacesById = $state<Record<string, SurfaceRecord>>({});
  canvasUnreadCount = $state(0);
  activeCanvasPageId = $state<string>('main');
  canvasUnreadByPage = $state<Record<string, number>>({});
  isRunning = $state(false);
  hasError = $state(false);
  status = $state<ThreadStatus>('idle');
  runStartedAtMs = $state<number | null>(null);
  activeRunId = $state<string | null>(null);
  private runtimeId: string | null = null;
  title = $state<string | null>(null);
  pinned = $state(false);
  archived = $state(false);
  modelLabel = $state<string | null>(null);
  modelDisplayName = $state<string | null>(null);
  reasoningEffort = $state<ReasoningEffort | null>(null);
  contextWindow = $state<number | null>(null);
  permissionMode = $state<PermissionMode | null>(null);
  worktreePath = $state<string | null>(null);
  branch = $state<string | null>(null);
  pendingInterrupts = $state<InterruptPrompt[]>([]);
  submittingRequestId = $state<string | null>(null);
  pendingAskUser = $state<AskUserPrompt | null>(null);
  queue = $state<QueuedPrompt[]>([]);
  statusChips = $state<StatusChip[]>([]);
  composerDraft = $state('');
  unread = $state(false);
  hydrated = $state(false);
  lastActivityAt = $state<number>(Date.now());
  usage = $state<UsageTotals>({
    inputTokens: 0,
    outputTokens: 0,
    totalTokens: 0,
    reasoningTokens: 0,
    cachedInputTokens: 0,
    lastInputTokens: 0,
  });

  // Wire/stream reducer working state (non-reactive internal cursor)
  wireMessages: WireMessage[] = [];
  activeTextId: string | null = null;
  activeReasoningId: string | null = null;
  activeToolId: string | null = null;
  streamToolCalls: Map<string, { id: string; name: string; args: string }> = new Map();
  streamAssistantText = '';
  streamAssistantMsgId: string | null = null;

  private lastAppliedSeq = 0;
  private hydrationEvents: AGUIEvent[] | null = null;

  constructor(projectId: string, threadId: string) {
    this.projectId = projectId;
    this.id = threadId;
  }

  get canvasPages(): CanvasPage[] {
    const pages = this.canvasLayout.pages;
    if (Array.isArray(pages) && pages.length > 0) return pages;
    return [{ id: 'main', title: 'Main', order: [...this.canvasLayout.order] }];
  }

  get resolvedActiveCanvasPageId(): string {
    const pages = this.canvasPages;
    if (pages.some((p) => p.id === this.activeCanvasPageId)) {
      return this.activeCanvasPageId;
    }
    return pages[0]?.id ?? 'main';
  }

  get canvasTiles(): SurfaceRecord[] {
    const out: SurfaceRecord[] = [];
    for (const iid of this.canvasLayout.order) {
      const rec = this.surfacesById[iid];
      if (rec && rec.placement === 'canvas') out.push(rec);
    }
    return out;
  }

  get activePageCanvasTiles(): SurfaceRecord[] {
    const activeId = this.resolvedActiveCanvasPageId;
    const page = this.canvasPages.find((p) => p.id === activeId);
    if (!page) return this.canvasTiles;
    const out: SurfaceRecord[] = [];
    for (const iid of page.order) {
      const rec = this.surfacesById[iid];
      if (rec && rec.placement === 'canvas') out.push(rec);
    }
    return out;
  }

  get needsAttention(): boolean {
    return (
      this.status === 'needs_approval' ||
      this.status === 'needs_answer' ||
      this.pendingInterrupts.length > 0 ||
      this.pendingAskUser !== null
    );
  }

  appendUserPrompt(
    content: string | UserContentPart[],
    messageId?: string,
    explicitAttachments?: UserAttachmentPreview[],
  ): string {
    const id = messageId || defaultMakeId('user');
    const parsed = parseWireUserContent(content);
    const attachments =
      explicitAttachments && explicitAttachments.length > 0
        ? explicitAttachments
        : parsed.attachments;
    const parsedAction =
      attachments.length === 0 ? parseSurfaceActionPrompt(parsed.text) : null;
    if (parsedAction) {
      if (!this.items.some((it) => it.kind === 'surface-action' && it.id === id)) {
        this.items.push({
          kind: 'surface-action',
          id,
          ...parsedAction,
        });
      }
    } else if (!this.items.some((it) => it.kind === 'user' && it.id === id)) {
      this.items.push({
        kind: 'user',
        id,
        text: parsed.text,
        ...(attachments.length > 0 ? { attachments } : {}),
      });
    }
    if (!this.wireMessages.some((m) => m.id === id)) {
      this.wireMessages.push({ id, role: 'user', content });
    }
    if (!this.title) {
      const compact = parsedAction
        ? `${parsedAction.title} · ${parsedAction.label}`.trim()
        : parsed.text.trim().replace(/\s+/g, ' ');
      if (compact) {
        this.title = compact.slice(0, 72);
      } else if (attachments.length > 0) {
        this.title =
          attachments.length === 1
            ? attachments[0].name.slice(0, 72)
            : `${attachments.length} attachments`;
      }
    }
    this.lastActivityAt = Date.now();
    return id;
  }

  /** Forget the journal cursor, e.g. after the server restarts and numbers events from 1 again. */
  resetSequence(): void {
    this.lastAppliedSeq = 0;
    if (this.hydrationEvents) this.hydrationEvents.length = 0;
  }

  applySurfacesProjection(proj: ThreadSurfacesProjection | null | undefined): void {
    hydrateCanvasProjection(this, proj);
  }

  applyEvent(
    ev: AGUIEvent,
    opts?: {
      isActive?: boolean;
      onNotice?: (text: string) => void;
      onCanvasCommit?: (commit: CanvasCommitValue, status: 'applied' | 'duplicate' | 'gap') => void;
    },
  ): void {
    if (typeof ev.seq === 'number') {
      if (ev.seq <= this.lastAppliedSeq) return;
      this.lastAppliedSeq = ev.seq;
    }
    this.hydrationEvents?.push(ev);
    const type = String(ev.type || '');
    this.lastActivityAt = Date.now();

    if (type === 'CUSTOM') {
      const name = String(ev.name || '');
      const val = (ev.value as Record<string, unknown> | undefined) ?? {};

      if (name === CANVAS_COMMIT_EVENT_NAME) {
        if (!isCanvasCommitValue(val)) return;
        const status = applyCanvasCommit(this, val);
        if (status !== 'duplicate') {
          opts?.onCanvasCommit?.(val, status);
        }
        return;
      }

      if (name === USER_SUBMITTED_EVENT_NAME) {
        const rawContent = val.content;
        const msgId = typeof val.messageId === 'string' && val.messageId ? val.messageId : undefined;
        if (typeof rawContent === 'string' && rawContent) {
          this.appendUserPrompt(rawContent, msgId);
        } else if (Array.isArray(rawContent) && rawContent.length > 0) {
          this.appendUserPrompt(rawContent as UserContentPart[], msgId);
        }
        return;
      }

      if (name === QUEUE_UPDATED_EVENT_NAME) {
        const rawQueue = Array.isArray(val.queue) ? (val.queue as QueuedPrompt[]) : [];
        this.queue = rawQueue;
        return;
      }

      if (name === STEER_DELIVERED_EVENT_NAME) {
        const rawContent = val.content;
        const text = typeof val.text === 'string' ? val.text : '';
        const steerId = typeof val.id === 'string' ? `steer-${val.id}` : defaultMakeId('steer');
        if (Array.isArray(rawContent) && rawContent.length > 0) {
          this.appendUserPrompt(rawContent as UserContentPart[], steerId);
        } else if (text) {
          this.appendUserPrompt(text, steerId);
        }
        return;
      }

      if (name === THREAD_STATUS_EVENT_NAME) {
        const st = val.status as ThreadStatus | undefined;
        if (st) {
          // A late status from a second stream can arrive after the prompt itself.
          if (st === 'running' && this.pendingAskUser) return;
          this.status = st;
          this.isRunning =
            st === 'running' ||
            ((st === 'needs_answer' || st === 'needs_approval') && this.activeRunId !== null);
          if (st === 'idle' || st === 'error') this.pendingAskUser = null;
          if (st === 'running' && this.runStartedAtMs === null) {
            this.runStartedAtMs = Date.now();
          }
          if (!this.isRunning) {
            this.runStartedAtMs = null;
          }
        }
        return;
      }
    }

    const previousPrompt = this.pendingAskUser;
    applyAguiEvent(this, ev, {
      onAnnounce: opts?.onNotice,
    });
    recordWireEvent(this, ev);

    if (ev.name === ASK_USER_RESOLVED_EVENT_NAME && previousPrompt && !this.pendingAskUser) {
      if (this.activeRunId !== null) {
        this.status = 'running';
      } else {
        this.status = 'idle';
        this.isRunning = false;
        this.runStartedAtMs = null;
      }
    }
    if (type === 'RUN_STARTED') {
      this.status = 'running';
      if (typeof ev.runId === 'string') this.activeRunId = ev.runId;
    } else if (type === 'RUN_FINISHED') {
      this.activeRunId = null;
      if (this.pendingInterrupts.length > 0) {
        this.status = 'needs_approval';
      } else {
        this.status = 'idle';
      }
      if (!opts?.isActive) this.unread = true;
    } else if (type === 'RUN_ERROR') {
      this.activeRunId = null;
      this.status = 'error';
      if (!opts?.isActive) this.unread = true;
    } else if (type === 'CUSTOM' && String(ev.name || '') === ASK_USER_EVENT_NAME) {
      this.isRunning = this.activeRunId !== null;
      this.status = this.pendingAskUser?.approval_tool ? 'needs_approval' : 'needs_answer';
      if (!opts?.isActive) this.unread = true;
    }
  }

  hydrating = $state(false);

  async hydrate(snapshot: Promise<ThreadSnapshotResponse>): Promise<void> {
    const events: AGUIEvent[] = [];
    this.hydrationEvents = events;
    this.hydrating = true;
    try {
      const snap = await snapshot;
      if (this.hydrationEvents !== events) return;
      this.hydrationEvents = null;
      this.hydrateFromSnapshot(snap);
      for (const event of events) this.applyEvent(event, { isActive: true });
    } finally {
      if (this.hydrationEvents === events) this.hydrationEvents = null;
      if (this.hydrationEvents === null) this.hydrating = false;
    }
  }

  private hydrateFromSnapshot(snap: ThreadSnapshotResponse): void {
    if (snap.runtimeId && this.runtimeId && this.runtimeId !== snap.runtimeId) this.resetSequence();
    this.runtimeId = snap.runtimeId ?? this.runtimeId;
    this.lastAppliedSeq = 0;
    this.items = [];
    this.wireMessages = [];
    this.pendingInterrupts = [];
    this.pendingAskUser = null;
    this.activeTextId = null;
    this.activeReasoningId = null;
    this.activeToolId = null;
    this.streamToolCalls.clear();
    this.streamAssistantText = '';
    this.streamAssistantMsgId = null;

    if (snap.snapshot) {
      applyAguiEvent(this, snap.snapshot);
    }
    // Hydrate authoritative Canvas & inline surfaces BEFORE replaying liveEvents so
    // any already-included `ara.canvas.commit` in liveEvents dedupes by `canvasRev`.
    hydrateCanvasProjection(this, snap.surfaces);
    if (Array.isArray(snap.liveEvents) && snap.liveEvents.length > 0) {
      for (const liveEv of snap.liveEvents) {
        this.applyEvent(liveEv, { isActive: true });
      }
    }

    this.status = snap.status || 'idle';
    this.hasError = this.status === 'error';
    this.isRunning = snap.status === 'running' || snap.status === 'needs_answer' ||
      (snap.status === 'needs_approval' && Boolean(snap.pendingAskUser?.approval_tool));
    this.activeRunId = snap.activeRunId ?? null;
    if (this.isRunning && this.runStartedAtMs === null) {
      this.runStartedAtMs = Date.now();
    } else if (!this.isRunning) {
      this.runStartedAtMs = null;
    }

    if (snap.summary) {
      this.title = snap.summary.title || this.title;
      this.pinned = Boolean(snap.summary.pinned);
      this.archived = Boolean(snap.summary.archived);
      this.worktreePath = snap.summary.worktree_path ?? this.worktreePath;
      this.branch = snap.summary.branch ?? this.branch;
    }
    if (snap.worktreePath) this.worktreePath = snap.worktreePath;
    if (snap.branch) this.branch = snap.branch;
    if (snap.model) this.modelLabel = snap.model;
    if (snap.modelDisplayName) this.modelDisplayName = snap.modelDisplayName;
    if (snap.reasoningEffort !== undefined) this.reasoningEffort = snap.reasoningEffort ?? null;
    if (snap.permissionMode) this.permissionMode = snap.permissionMode;
    if (snap.contextWindow !== undefined) this.contextWindow = snap.contextWindow ?? null;
    if (Array.isArray(snap.queue)) this.queue = snap.queue;
    this.pendingAskUser = snap.pendingAskUser ?? null;
    if (Array.isArray(snap.pendingInterrupts) && snap.pendingInterrupts.length > 0) {
      this.pendingInterrupts = snap.pendingInterrupts.map((intr, idx) => ({
        id: String(intr.id ?? intr.interruptId ?? `intr-${idx}`),
        reason: typeof intr.reason === 'string' ? intr.reason : null,
        message: String(intr.message ?? intr.reason ?? 'Tool approval required'),
        toolCallId:
          typeof intr.toolCallId === 'string'
            ? intr.toolCallId
            : typeof intr.tool_call_id === 'string'
              ? intr.tool_call_id
              : null,
        metadata:
          intr.metadata && typeof intr.metadata === 'object'
            ? (intr.metadata as Record<string, unknown>)
            : null,
      }));
    }
    this.lastAppliedSeq = snap.lastSeq;
    this.hydrated = true;
  }

  settle(): void {
    settleInFlightItems(this);
  }
}
