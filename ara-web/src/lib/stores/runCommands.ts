import * as clientPerf from '../client-perf';
import { workbenchInternals } from './workbenchInternals';
import { reqOptsFor, activeRequestOptions } from './connection.svelte';
import { ensureProjectExpanded, ensureThreadInProjectSessions } from './projectSessions';
import { syncThreadStatus, threadKey } from './threadRegistry.svelte';
import {
  fetchThreadSnapshot,
  startThreadRun,
  streamAguiRun,
  ThreadRunRequestError,
  UnauthorizedError,
  type AGUIRequestOptions,
  HttpStatusError,
  cancelThreadRun,
  deleteThreadQueueItem,
  enqueueThreadPrompt,
  patchThreadQueueItem,
  streamCommand,
  submitAskUserAnswer,
} from '../agui';
import type { A2UIActionMessage } from '../a2ui';
import type {
  HealthResponse,
  InterruptDecision,
  ThreadStatus,
  UserContentPart,
  UserAttachmentPreview,
} from '../types';
import { defaultMakeId as makeId } from './wireHistory';
import type { ThreadStore } from './thread.svelte';
import type { WorkbenchStore } from './workbench.svelte';
import { runSlashCommand } from './slashCommands';
import { persistLastRoute } from './preferences';

export interface RunPayload {
  prompt?: string;
  content?: UserContentPart[];
  messageId?: string;
  queueMode?: 'steer' | 'followUp';
  resume?: InterruptDecision[];
  a2uiAction?: A2UIActionMessage;
}

interface RunCommandsPort {
  workerStopped(projectId: string): boolean;
  wakeProject(projectId: string): Promise<boolean>;
  projectHealth(projectId: string): HealthResponse | undefined;
  syncThreadStatus(projectId: string, threadId: string, status: ThreadStatus): void;
  invalidateThread(): void;
  startProjectJournal(projectId: string): void;
  chatAgentFor(threadId: string): string;
  isScratch(projectId: string): boolean;
  requireAuth(): void;
  isForeground(thread: ThreadStore): boolean;
  refreshSessions(projectId: string): Promise<void>;
  clientId?: () => string;
}

export class RunCommands {
  readonly pendingRunStarts = new Map<string, boolean>();
  readonly fallbackRunAborts = new Map<string, AbortController>();

  constructor(private readonly port: RunCommandsPort) {}

  async dispatchThreadRun(
    projectId: string,
    thread: ThreadStore,
    opts: AGUIRequestOptions,
    payload: RunPayload,
  ): Promise<void> {
    if (this.port.workerStopped(projectId) && !(await this.port.wakeProject(projectId))) return;
    const pendingInterrupts = thread.pendingInterrupts;
    if (payload.resume) thread.pendingInterrupts = [];
    thread.isRunning = true;
    thread.status = 'running';
    thread.runStartedAtMs = Date.now();
    this.port.syncThreadStatus(projectId, thread.id, 'running');
    this.port.invalidateThread();
    this.port.startProjectJournal(projectId);

    const runId = clientPerf.newRunId();
    const health = this.port.projectHealth(projectId);
    const upload = health?.clientPerfVersion === 1;
    const trace = upload || health?.turnTraceContext ? clientPerf.generateTraceContext() : null;
    const traceparent = health?.turnTraceContext ? trace?.traceparent : undefined;
    const baseUrl = opts.baseUrl ?? '';
    this.pendingRunStarts.set(runId, false);
    clientPerf.setForeground(baseUrl, thread.id);
    clientPerf.beginRun(runId, thread.id, baseUrl, opts.token ?? null, upload, trace);

    try {
      const clientId = this.port.clientId?.();
      const started = await startThreadRun(opts, thread.id, {
        ...payload,
        runId,
        traceparent,
        ...(clientId ? { clientId } : {}),
        ...(this.port.isScratch(projectId) ? { agent: this.port.chatAgentFor(thread.id) } : {}),
        model: thread.modelLabel ?? undefined,
        reasoningEffort: thread.reasoningEffort,
        permissionMode: thread.permissionMode ?? undefined,
      });
      if (!this.pendingRunStarts.get(runId) && thread.isRunning && started.runId) {
        thread.activeRunId = started.runId;
      }
      if (started.queued) {
        clientPerf.cancelRun(runId);
        if (started.entry && !thread.queue.some((q) => q.id === started.entry!.id)) {
          thread.queue = [...thread.queue, started.entry];
        }
        return;
      }
      if (started.runId !== runId) {
        clientPerf.cancelRun(runId);
      }
    } catch (err) {
      if (err instanceof ThreadRunRequestError && (err.status === 404 || err.status === 405)) {
        const accepted = await this.runFallbackDirectStream(projectId, thread, opts, {
          runId,
          traceparent,
          resume: payload.resume,
          ...(payload.a2uiAction ? { a2uiAction: payload.a2uiAction } : {}),
        });
        if (!accepted && payload.resume) this.settleThreadDispatch(projectId, thread, pendingInterrupts);
        return;
      }

      // A transport/response failure may happen after the server committed the run.
      const snapshot = await fetchThreadSnapshot(opts, thread.id).catch(() => null);
      if (this.pendingRunStarts.get(runId) || snapshot?.activeRunId === runId) {
        if (snapshot?.activeRunId === runId && !this.pendingRunStarts.get(runId)) {
          thread.activeRunId = runId;
        }
        return;
      }

      clientPerf.cancelRun(runId);
      if (snapshot?.activeRunId) {
        thread.activeRunId = snapshot.activeRunId;
        thread.isRunning = true;
        thread.status = 'running';
        this.port.syncThreadStatus(projectId, thread.id, 'running');
      } else {
        this.settleThreadDispatch(projectId, thread, pendingInterrupts);
      }
      this.pushRunError(thread, err);
    } finally {
      this.pendingRunStarts.delete(runId);
    }
  }

  private settleThreadDispatch(
    projectId: string, thread: ThreadStore, pendingInterrupts = thread.pendingInterrupts,
  ): void {
    thread.settle();
    thread.activeRunId = null;
    thread.isRunning = false;
    thread.runStartedAtMs = null;
    thread.pendingInterrupts = pendingInterrupts;
    thread.status = pendingInterrupts.length ? 'needs_approval' : 'idle';
    this.port.syncThreadStatus(projectId, thread.id, thread.status);
  }

  private pushRunError(thread: ThreadStore, error: unknown): void {
    if (error instanceof UnauthorizedError) this.port.requireAuth();
    thread.items.push({
      kind: 'notice',
      id: makeId('notice'),
      text: error instanceof Error ? error.message : String(error),
      level: 'error',
    });
  }

  private async runFallbackDirectStream(
    projectId: string,
    thread: ThreadStore,
    opts: AGUIRequestOptions,
    run: Pick<RunPayload, 'a2uiAction' | 'resume'> & { runId: string; traceparent?: string },
  ): Promise<boolean> {
    const key = threadKey(projectId, thread.id);
    const controller = new AbortController();
    this.fallbackRunAborts.set(key, controller);
    let terminal = false;
    let accepted = false;
    try {
      const messages = thread.wireMessages;
      const clientId = this.port.clientId?.();
      const araProps: Record<string, unknown> = {
        ...(this.port.isScratch(projectId) ? { agent: this.port.chatAgentFor(thread.id) } : {}),
        ...(clientId ? { clientId } : {}),
      };
      for await (const ev of streamAguiRun(opts, {
        runId: run.runId,
        traceparent: run.traceparent,
        resume: run.resume,
        threadId: thread.id,
        messages,
        forwardedProps: {
          ...(run.a2uiAction ? { a2uiAction: run.a2uiAction } : {}),
          ...(Object.keys(araProps).length > 0 ? { ara: araProps } : {}),
        },
        signal: controller.signal,
      })) {
        accepted = true;
        clientPerf.recordFirstEvent(run.runId);
        thread.applyEvent({ ...ev, runId: run.runId }, {
          isActive: this.port.isForeground(thread),
        });
        this.port.syncThreadStatus(projectId, thread.id, thread.status);
        if (ev.type === 'RUN_FINISHED' || ev.type === 'RUN_ERROR') {
          terminal = true;
          clientPerf.finishRun(run.runId);
        }
      }
    } catch (err) {
      if (!controller.signal.aborted) this.pushRunError(thread, err);
    } finally {
      this.fallbackRunAborts.delete(key);
      if (!terminal) {
        clientPerf.cancelRun(run.runId);
        this.settleThreadDispatch(projectId, thread);
      }
      void this.port.refreshSessions(projectId);
    }
    return accepted;
  }
}

export async function sendPrompt(this: WorkbenchStore,
  rawText: string,
  queueMode: 'steer' | 'followUp' = 'steer',
  contentParts?: UserContentPart[],
  attachments?: UserAttachmentPreview[],
) {
  const drafts = this[workbenchInternals].drafts;
  const text = rawText.trim();
  const hasContentParts = Boolean(contentParts && contentParts.length > 0);
  if (!text && !hasContentParts) return;

  if (!hasContentParts && text.startsWith('/')) {
    await handleSlashCommand(this, text);
    return;
  }

  const projectId = this.activeProjectId;
  const thread = this.activeThread;
  try {
    await this[workbenchInternals].canvas.flushDrafts();
  } catch {
    // Unsent Canvas edits stay queued; never let the agent act on stale server state.
    this.showToast('Canvas edits haven’t synced yet, so the prompt wasn’t sent. Try again.', 'warning');
    return;
  }
  const opts = reqOptsFor(this, projectId);
  const health = this.projectHealth[projectId];

  if (hasContentParts && health && health.workerStatus !== 'stopped' && health.multimodalInput !== true) {
    this.showToast(
      'Connected Ara server needs a restart to accept image/file attachments.',
      'error',
    );
    return;
  }

  // If this thread is ALREADY running, enqueue as mid-run steer (Enter) or follow-up (Alt+Enter)!
  if (thread.isRunning) {
    try {
      const entry = await enqueueThreadPrompt(opts, thread.id, text, queueMode, contentParts);
      drafts.clearPersistedDraft(projectId, thread.id);
      if (!thread.queue.some((q) => q.id === entry.id)) {
        thread.queue = [...thread.queue, entry];
      }
      this.announce(
        queueMode === 'steer' ? 'Queued steer for next step' : 'Queued follow-up after turn',
      );
    } catch (err) {
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
    return;
  }

  drafts.clearPersistedDraft(projectId, thread.id);
  persistLastRoute(projectId, thread.id);
  const messageId = thread.appendUserPrompt(
    hasContentParts ? contentParts! : text,
    undefined,
    attachments,
  );
  ensureProjectExpanded(this, projectId);
  ensureThreadInProjectSessions(this, projectId, thread, { touchUpdatedAt: true });
  this.syncDocumentTitle();
  await this[workbenchInternals].runCommands.dispatchThreadRun(projectId, thread, opts, {
    ...(hasContentParts ? { content: contentParts } : { prompt: text }),
    messageId,
    queueMode,
  });
}

export async function editQueueItem(this: WorkbenchStore, entryId: string, text: string, kind?: 'steer' | 'followUp') {
  const thread = this.activeThread;
  try {
    const updated = await patchThreadQueueItem(activeRequestOptions(this), thread.id, entryId, { text, kind });
    thread.queue = thread.queue.map((q) => (q.id === entryId ? updated : q));
  } catch (err) {
    this.showToast(err instanceof Error ? err.message : String(err), 'error');
  }
}

export async function removeQueueItem(this: WorkbenchStore, entryId: string) {
  const thread = this.activeThread;
  try {
    await deleteThreadQueueItem(activeRequestOptions(this), thread.id, entryId);
    thread.queue = thread.queue.filter((q) => q.id !== entryId);
  } catch (err) {
    this.showToast(err instanceof Error ? err.message : String(err), 'error');
  }
}

export async function withdrawLastQueueItem(this: WorkbenchStore): Promise<string | null> {
  const thread = this.activeThread;
  if (thread.queue.length === 0) return null;
  const last = thread.queue[thread.queue.length - 1];
  await this.removeQueueItem(last.id);
  thread.composerDraft = last.text;
  this[workbenchInternals].drafts.scheduleDraftPersist(thread.projectId, thread.id, last.text);
  return last.text;
}

export async function cancelActiveRun(this: WorkbenchStore) {
  const runCommands = this[workbenchInternals].runCommands;
  const projectId = this.activeProjectId;
  const thread = this.activeThread;
  const key = threadKey(projectId, thread.id);
  thread.pendingAskUser = null;
  const fallback = runCommands.fallbackRunAborts.get(key);
  if (fallback) {
    fallback.abort();
    runCommands.fallbackRunAborts.delete(key);
  }
  try {
    await cancelThreadRun(reqOptsFor(this, projectId), thread.id);
  } catch {
    // ignore if already finished
  }
  thread.settle();
  thread.isRunning = false;
  thread.activeRunId = null;
  thread.runStartedAtMs = null;
  thread.status = 'idle';
  syncThreadStatus(this, projectId, thread.id, 'idle');
  this.announce('Run cancelled');
}

export async function resolveInterrupts(this: WorkbenchStore, decisions: InterruptDecision[]) {
  const projectId = this.activeProjectId;
  const thread = this.activeThread;
  if (thread.isRunning) return;
  await this[workbenchInternals].runCommands.dispatchThreadRun(projectId, thread, reqOptsFor(this, projectId), { resume: decisions });
}

export async function submitAskUser(this: WorkbenchStore,
  answers: Record<string, string[]>,
  customAnswers: Record<string, string>,
  cancelled = false,
  requestId = this.pendingAskUser?.request_id,
) {
  const thread = this.activeThread;
  const pending = thread.pendingAskUser;
  if (!pending || pending.request_id !== requestId || thread.submittingRequestId === requestId) return;
  thread.submittingRequestId = pending.request_id;
  try {
    await submitAskUserAnswer(activeRequestOptions(this), pending.request_id, {
      answers,
      custom_answers: customAnswers,
      cancelled,
    });
    if (thread.pendingAskUser?.request_id === pending.request_id) {
      thread.pendingAskUser = null;
      if (thread.isRunning) {
        thread.status = 'running';
        syncThreadStatus(this, thread.projectId, thread.id, 'running');
      }
    }
    if (pending.approval_tool) {
      const action = cancelled ? 'Dismissed approval for' : answers.Approval?.[0] === 'Approve' ? 'Approved' : 'Denied';
      this.announce(`${action} ${pending.approval_tool}`);
    } else {
      this.announce(cancelled ? 'Dismissed question' : 'Submitted answer');
    }
  } catch (err) {
    if (err instanceof UnauthorizedError) {
      this.authRequired = true;
      return;
    }
    if (thread.pendingAskUser?.request_id !== pending.request_id) return;
    if (err instanceof HttpStatusError && err.status === 404) {
      thread.pendingAskUser = null;
      this.showToast('Prompt expired on server.', 'warning');
      if (!(await this.hydrateThread(thread.projectId, thread.id))) {
        settleExpiredPrompt(this, thread);
      }
    } else {
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  } finally {
    if (thread.submittingRequestId === pending.request_id) thread.submittingRequestId = null;
  }
}

function settleExpiredPrompt(store: WorkbenchStore, thread: ThreadStore) {
  if (thread.pendingAskUser) return;
  const key = threadKey(thread.projectId, thread.id);
  if (store[workbenchInternals].runCommands.fallbackRunAborts.has(key)) {
    thread.status = 'running';
  } else {
    thread.settle();
    thread.isRunning = false;
    thread.activeRunId = null;
    thread.runStartedAtMs = null;
    thread.status = thread.pendingInterrupts.length > 0 ? 'needs_approval' : 'idle';
  }
  syncThreadStatus(store, thread.projectId, thread.id, thread.status);
}

export async function handleSlashCommand(store: WorkbenchStore, raw: string) {
  await runSlashCommand(
    store, raw, store.projectHealth[store.activeProjectId]?.commands ?? [],
    store.customizations, (command) => runCoreCommand(store, command),
  );
}

async function runCoreCommand(store: WorkbenchStore, command: string) {
  // Core plugin command / prompt template
  const thread = store.activeThread;
  try {
    for await (const ev of streamCommand(activeRequestOptions(store), command, undefined, thread.id)) {
      thread.applyEvent(ev, {
        isActive: true,
        onCanvasCommit: (c, st) => store[workbenchInternals].stage.handleCanvasCommit(thread.projectId, thread.id, c, st),
      });
      syncThreadStatus(store, thread.projectId, thread.id, thread.status);
    }
    await store.refreshSessions();
  } catch (err) {
    if (err instanceof UnauthorizedError) {
      store.authRequired = true;
      return;
    }
    store.showToast(err instanceof Error ? err.message : String(err), 'error');
  }
}
