import { ASK_USER_EVENT_NAME, ASK_USER_RESOLVED_EVENT_NAME, CANVAS_ACTIVITY_EVENT_NAME, CANVAS_COMMIT_EVENT_NAME, JOURNAL_GAP_EVENT_NAME } from '@ara/ui/protocol';
import type { CanvasActivityEvent, CanvasCommitValue } from '@ara/ui/protocol/canvas';
import type { AGUIEvent } from '@ara/ui/protocol/events';
import type { ThreadSnapshotResponse } from '@ara/ui/protocol/sessions';
import type { AraAppBridge } from '../../../shared/ipc';
import { toIpcPlain } from './bridge';
import { emptyTranscript, reduceChat } from './chatReducer';
import { createChatSession } from './copilotClient';

type ForwardedProps = Record<string, unknown>;

interface ChatCallbacks {
  identity?: () => { sessionId: string; title: string } | undefined;
  onThread?: (threadId: string) => void;
  onAskUser?: () => void;
  onCanvasCommit?: (event: CanvasCommitValue) => void;
  onCanvasActivity?: (event: CanvasActivityEvent) => void;
  onStaleCoDriver?: () => Promise<ForwardedProps | null>;
  onDone?: () => void;
}

export class ChatSession {
  resetVersion = $state(0);
  threadId = $state<string | null>(null);
  streaming = $state(false);
  answering = $state(false);
  answerError = $state('');
  private transcript = $state.raw(emptyTranscript());
  items = $derived(this.transcript.items);
  askUser = $derived(this.transcript.askUser);
  private abort: (() => void) | null = null;
  private generation = 0;
  private lastSeq = 0;
  private resolved = new Set<string>();

  constructor(private bridge: AraAppBridge, private callbacks: ChatCallbacks = {}) {}

  reset(threadId: string | null = null): void {
    this.resetVersion++;
    this.generation++;
    this.abort?.();
    this.abort = null;
    this.threadId = threadId;
    this.streaming = false;
    this.answering = false;
    this.answerError = '';
    this.lastSeq = 0;
    this.resolved.clear();
    this.transcript = emptyTranscript();
  }

  handleEvent(event: AGUIEvent): void {
    if (event.type === 'CUSTOM' && event.value && typeof event.value === 'object') {
      const value = event.value as { threadId?: string; thread_id?: string; request_id?: string };
      const thread = value.threadId ?? value.thread_id;
      if (event.name === CANVAS_COMMIT_EVENT_NAME) {
        this.callbacks.onCanvasCommit?.(value as CanvasCommitValue);
        return;
      }
      if (event.name === CANVAS_ACTIVITY_EVENT_NAME) {
        this.callbacks.onCanvasActivity?.(value as CanvasActivityEvent);
        return;
      }
      if (thread && thread !== this.threadId) return;
      if (event.name === ASK_USER_RESOLVED_EVENT_NAME && value.request_id) this.resolved.add(value.request_id);
      if (event.name === ASK_USER_EVENT_NAME && value.request_id && this.resolved.has(value.request_id)) return;
    }
    if (typeof event.seq === 'number') {
      if (event.seq <= this.lastSeq) return;
      this.lastSeq = event.seq;
    }
    const previous = this.askUser;
    this.transcript = reduceChat(this.transcript, event);
    if (previous?.request_id !== this.askUser?.request_id) {
      this.answerError = '';
      if (this.askUser) this.callbacks.onAskUser?.();
    }
  }

  async hydrateFromSnapshot(threadId: string): Promise<ThreadSnapshotResponse | null> {
    if (this.threadId !== threadId) this.reset(threadId);
    const generation = this.generation;
    const result = await this.bridge.request<ThreadSnapshotResponse>({
      path: `/threads/${encodeURIComponent(threadId)}/snapshot`,
    });
    if (generation !== this.generation || !result.ok || !result.data) return null;
    const snapshot = result.data;
    const original = this.transcript;
    if (snapshot.snapshot) {
      this.transcript = reduceChat(emptyTranscript(), snapshot.snapshot);
      for (const event of snapshot.liveEvents ?? []) this.transcript = reduceChat(this.transcript, event);
    }
    this.lastSeq = Math.max(this.lastSeq, snapshot.lastSeq ?? 0);
    const prompt = snapshot.pendingAskUser;
    this.transcript = {
      ...(snapshot.snapshot ? this.transcript : original),
      askUser: prompt && !this.resolved.has(prompt.request_id) ? prompt : null,
    };
    if (this.askUser) this.callbacks.onAskUser?.();
    if (snapshot.activeRunId && !this.streaming) this.followRun(snapshot);
    return snapshot;
  }

  private followRun(snapshot: ThreadSnapshotResponse): void {
    const generation = this.generation;
    const params = new URLSearchParams({ after: String(snapshot.lastSeq ?? 0) });
    if (snapshot.runtimeId) params.set('runtimeId', snapshot.runtimeId);
    this.streaming = true;
    const path = `/threads/${encodeURIComponent(snapshot.threadId)}/events?${params}`;
    this.abort = this.bridge.subscribe(path, (event) => {
      if (generation !== this.generation) return;
      if (event.kind === 'error' || event.kind === 'done') {
        this.finish();
        return;
      }
      if (event.kind !== 'event' || !event.data || typeof event.data !== 'object') return;
      const data = event.data as AGUIEvent;
      if (data.name === JOURNAL_GAP_EVENT_NAME) {
        this.abort?.();
        this.finish();
        void this.hydrateFromSnapshot(snapshot.threadId);
        return;
      }
      this.handleEvent(data);
      if (data.runId === snapshot.activeRunId && (data.type === 'RUN_FINISHED' || data.type === 'RUN_ERROR')) {
        this.abort?.();
        this.finish();
      }
    });
  }

  async send(prompt: string, options: { forwardedProps?: ForwardedProps } = {}): Promise<void> {
    const content = prompt.trim();
    if (!content || this.streaming || this.askUser) return;
    this.streaming = true;
    const generation = ++this.generation;
    const id = globalThis.crypto.randomUUID();
    try {
      if (!this.threadId) {
        const threadId = await createChatSession(this.bridge, this.callbacks.identity?.());
        if (generation !== this.generation) return;
        if (!threadId) throw new Error('Ara did not return a session ID.');
        this.threadId = threadId;
        this.callbacks.onThread?.(threadId);
      }
      this.transcript = {
        ...this.transcript, items: [...this.items, { kind: 'user', id, text: content }],
      };
      this.stream(generation, { id, role: 'user', content }, options.forwardedProps, false);
    } catch (error) {
      if (generation === this.generation) this.fail(error);
    }
  }

  private stream(generation: number, message: Record<string, unknown>, forwardedProps: ForwardedProps = {}, retry = false): void {
    const stop = this.bridge.streamChat(toIpcPlain({
      threadId: this.threadId, runId: globalThis.crypto.randomUUID(), state: {},
      messages: [message], tools: [], context: [], forwardedProps,
    }), (event) => {
      if (generation !== this.generation) return;
      if (event.kind === 'event' && event.data && typeof event.data === 'object') {
        this.handleEvent(event.data as AGUIEvent);
      } else if (event.kind === 'error') {
        this.abort = null;
        if (!retry && event.status === 409 && event.code === 'stale_page_rev' && this.callbacks.onStaleCoDriver) {
          void this.retry(generation, message);
        } else {
          this.fail(event.error || 'The Ara stream was interrupted.');
        }
      } else if (event.kind === 'done') {
        this.finish();
      }
    });
    if (generation === this.generation && this.streaming) this.abort = stop;
    else stop();
  }

  private async retry(generation: number, message: Record<string, unknown>): Promise<void> {
    try {
      const updated = await this.callbacks.onStaleCoDriver?.();
      if (generation !== this.generation) return;
      if (!updated) throw new Error('Could not refresh the CoDriver context.');
      this.stream(generation, message, updated, true);
    } catch (error) {
      if (generation === this.generation) this.fail(error);
    }
  }

  private finish(): void {
    this.abort = null;
    this.streaming = false;
    this.callbacks.onDone?.();
  }

  private fail(error: unknown): void {
    this.handleEvent({ type: 'RUN_ERROR', message: error instanceof Error ? error.message : String(error) });
    this.finish();
  }

  async stop(): Promise<void> {
    const thread = this.threadId;
    const generation = ++this.generation;
    this.abort?.();
    this.handleEvent({ type: 'RUN_FINISHED' });
    this.answering = false;
    this.answerError = '';
    this.abort = null;
    try {
      if (thread) {
        const result = await this.bridge.request({ method: 'POST', path: `/threads/${encodeURIComponent(thread)}/cancel` });
        if (!result.ok) throw new Error(result.error || 'Could not stop the Ara turn.');
      }
    } catch (error) {
      if (generation === this.generation) this.fail(error);
    } finally {
      if (generation === this.generation && this.streaming) this.finish();
    }
  }

  async answerAskUser(answers: Record<string, string[]>, customAnswers: Record<string, string>, cancelled: boolean): Promise<void> {
    const id = this.askUser?.request_id;
    if (!id || this.answering) return;
    const generation = this.generation;
    this.answering = true;
    this.answerError = '';
    try {
      const result = await this.bridge.request({
        method: 'POST', path: `/ask-user/${encodeURIComponent(id)}`,
        body: toIpcPlain({ answers, custom_answers: customAnswers, cancelled }),
      });
      if (!result.ok && result.status !== 404) throw new Error(result.error || 'Could not submit the answer.');
      if (generation === this.generation) {
        this.handleEvent({ type: 'CUSTOM', name: ASK_USER_RESOLVED_EVENT_NAME, value: { request_id: id } });
      }
    } catch (error) {
      if (generation === this.generation && this.askUser?.request_id === id) {
        this.answerError = error instanceof Error ? error.message : 'Could not submit the answer.';
      }
    } finally {
      if (generation === this.generation) this.answering = false;
    }
  }
}
