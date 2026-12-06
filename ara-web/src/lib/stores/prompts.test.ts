import { handleProjectEvent } from './projectJournal';
import type { AGUIEvent } from '../types';
import { ASK_USER_EVENT_NAME, ASK_USER_RESOLVED_EVENT_NAME, JOURNAL_GAP_EVENT_NAME, THREAD_STATUS_EVENT_NAME } from '../protocol';
import { afterEach, expect, it, vi } from 'vitest';
import { ThreadStore } from './thread.svelte';
import { WorkbenchStore } from './workbench.svelte';
import type { ThreadSnapshotResponse } from '../types';

const prompt = { request_id: 'new', approval_tool: 'shell', questions: [] };
const ask = { type: 'CUSTOM', name: ASK_USER_EVENT_NAME, value: prompt, seq: 4 };
const resolve = { type: 'CUSTOM', name: ASK_USER_RESOLVED_EVENT_NAME, value: { request_id: 'new' }, seq: 5 };

afterEach(() => vi.unstubAllGlobals());

it.each(['RUN_FINISHED', 'RUN_ERROR', 'idle', 'error'])('keeps the current prompt until %s', (end) => {
  const thread = new ThreadStore('project', 'thread');
  thread.applyEvent(ask);
  thread.applyEvent({ type: 'CUSTOM', name: THREAD_STATUS_EVENT_NAME, value: { status: 'running' } });
  thread.applyEvent({ ...resolve, seq: undefined, value: { request_id: 'old' } });
  expect(thread.pendingAskUser).toEqual(prompt);
  thread.applyEvent(end.startsWith('RUN_') ? { type: end } :
    { type: 'CUSTOM', name: THREAD_STATUS_EVENT_NAME, value: { status: end } });
  expect(thread.pendingAskUser).toBeNull();
});

it('replays resolution received during hydration and ignores the earlier prompt on reconnect', async () => {
  const thread = new ThreadStore('project', 'thread');
  const snap: ThreadSnapshotResponse = {
    threadId: thread.id, summary: null, snapshot: { type: 'MESSAGES_SNAPSHOT', messages: [] },
    status: 'needs_approval', activeRunId: 'run', lastSeq: 4, pendingAskUser: prompt,
    queue: [], liveEvents: [ask], pendingInterrupts: [],
  };
  const loading = thread.hydrate(Promise.resolve(snap));
  thread.applyEvent(resolve);
  await loading;
  thread.applyEvent(ask);
  expect(thread.pendingAskUser).toBeNull();
});

it.each(['Approve', 'Deny'])('submits %s only once and announces the approval decision', async (decision) => {
  let finish!: (response: Response) => void;
  const post = vi.fn(() => new Promise<Response>(resolve => { finish = resolve; }));
  vi.stubGlobal('fetch', post);
  const store = new WorkbenchStore();
  store.activeThread.applyEvent(ask);
  const answers = { Approval: [decision] };
  const first = store.submitAskUser(answers, {}, false, 'new');
  await store.submitAskUser(answers, {}, false, 'new');
  expect(store.activeThread.submittingRequestId).toBe('new');
  expect(post).toHaveBeenCalledTimes(1);
  finish(new Response());
  await first;
  expect(store.pendingAskUser).toBeNull();
  expect(store.activeThread.submittingRequestId).toBeNull();
  expect(store.liveAnnouncement).toBe(decision === 'Approve' ? 'Approved shell' : 'Denied shell');
});

it('clears a pending question immediately on local cancel', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response()));
  const store = new WorkbenchStore();
  store.activeThread.applyEvent(ask);
  const cancelled = store.cancelActiveRun();
  expect(store.pendingAskUser).toBeNull();
  await cancelled;
});

it.each([404, 503])('handles HTTP %i when answering the current prompt', async (status) => {
  const store = new WorkbenchStore();
  store.activeThread.applyEvent(ask);
  const replacement = { ...prompt, request_id: 'replacement' };
  const fetch = vi.fn().mockResolvedValueOnce(new Response('Answer rejected', { status }))
    .mockResolvedValueOnce(Response.json({
      status: 'needs_approval', lastSeq: 6, pendingAskUser: replacement, queue: [],
    }));
  vi.stubGlobal('fetch', fetch);
  await store.submitAskUser({}, {}, false, 'new');
  if (status === 404) {
    expect(store.toast).toMatchObject({ tone: 'warning', text: 'Prompt expired on server.' });
    expect(fetch.mock.calls[1][0]).toContain('/snapshot');
    expect(store.pendingAskUser).toEqual(replacement);
  } else {
    expect(store.toast?.tone).toBe('error');
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(store.pendingAskUser).toEqual(prompt);
  }
  expect(store.activeThread.submittingRequestId).toBeNull();
});

it('ignores a late 404 for an earlier prompt', async () => {
  const store = new WorkbenchStore();
  let finish!: (response: Response) => void;
  const fetch = vi.fn(() => new Promise<Response>(resolve => { finish = resolve; }));
  vi.stubGlobal('fetch', fetch);
  store.activeThread.applyEvent(ask);
  const answer = store.submitAskUser({}, {}, false, 'new');
  const next = { ...prompt, request_id: 'next' };
  store.activeThread.applyEvent({ ...ask, seq: 5, value: next });
  finish(new Response('', { status: 404 }));
  await answer;
  expect(store.pendingAskUser).toEqual(next);
  expect(store.toast).toBeNull();
  expect(fetch).toHaveBeenCalledTimes(1);
});

it('applies events from a restarted server after a restart gap', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 404 })));
  const store = new WorkbenchStore();
  const handle = (ev: AGUIEvent) => handleProjectEvent(store, store.activeProjectId, ev);
  const threadId = store.activeThreadId;
  handle({ type: 'RUN_STARTED', threadId, runId: 'old', seq: 900 });
  expect(store.getThreadStatus(store.activeProjectId, threadId)).toBe('running');

  handle({ type: 'CUSTOM', name: JOURNAL_GAP_EVENT_NAME,
    value: { requestedAfter: 900, lastSeq: 2, restarted: true } });
  expect(store.getThreadStatus(store.activeProjectId, threadId)).toBe('idle');

  handle({ type: 'RUN_STARTED', threadId, runId: 'new', seq: 1 });
  handle({ type: 'RUN_FINISHED', threadId, runId: 'new', seq: 2 });
  expect(store.activeThread.activeRunId).toBeNull();
  expect(store.getThreadStatus(store.activeProjectId, threadId)).toBe('idle');
  handle({ type: 'RUN_STARTED', threadId, runId: 'next', seq: 3 });
  expect(store.activeThread.activeRunId).toBe('next');
});

it.each([false, true])('settles an expired prompt without a snapshot (stream open: %s)', async (streamOpen) => {
  const store = new WorkbenchStore();
  const thread = store.activeThread;
  let streamController: ReadableStreamDefaultController<Uint8Array> | undefined;
  const fetchMock = vi.fn(async (url) => {
    if (url === '/ag-ui') {
      return new Response(new ReadableStream<Uint8Array>({
        start(controller) {
          streamController = controller;
          const events = [{ type: 'RUN_STARTED' }, ask];
          const frames = events.map((event) => 'data: ' + JSON.stringify(event) + '\n\n').join('');
          controller.enqueue(new TextEncoder().encode(frames));
        },
      }), { headers: { 'Content-Type': 'text/event-stream' } });
    }
    return new Response('', { status: 404 });
  });
  vi.stubGlobal('fetch', fetchMock);
  let run: Promise<void> | undefined;
  if (streamOpen) {
    run = store.sendPrompt('requires approval');
    await vi.waitFor(() => expect(thread.status).toBe('needs_approval'));
  } else {
    thread.applyEvent({ type: 'RUN_STARTED', runId: 'r', seq: 3 });
    thread.applyEvent(ask);
  }
  try {
    await store.submitAskUser({}, {}, false, 'new');
    expect(store.pendingAskUser).toBeNull();
    expect(thread.status).toBe(streamOpen ? 'running' : 'idle');
    expect(thread.isRunning).toBe(streamOpen);
    expect(store.getThreadStatus(thread.projectId, thread.id)).toBe(thread.status);
  } finally {
    streamController?.close();
    await run;
    store.disconnect();
  }
});

it('keeps Canvas drafts and blocks the prompt when the Canvas chunk fails to load', async () => {
  const fetchMock = vi.fn<typeof fetch>(async () => Response.json({}));
  vi.stubGlobal('fetch', fetchMock);
  const store = new WorkbenchStore({
    canvasRuntimeLoader: { current: null, load: () => Promise.reject(new Error('chunk 404')) },
  });
  const thread = store.activeThread;
  thread.applySurfacesProjection({
    schemaVersion: 1, threadId: thread.id, canvasRev: 1, layout: { order: ['sf_1'], layoutRev: 1, userArranged: false },
    surfaces: [{
      instanceId: 'sf_1', surfaceId: 'tile', ownerKind: 'model', placement: 'canvas', contentRev: 1, size: 'normal',
      payload: { kind: 'a2ui', components: [], dataModel: { a: 1 } }, stale: false, createdAt: '', updatedAt: '',
    }],
  });
  store.connected = true;
  store.updateManagedSurfaceDataModel('sf_1', { a: 2 });
  await store.sendPrompt('ship it');

  expect(fetchMock.mock.calls.some(([path]) => String(path).endsWith('/runs'))).toBe(false);
  expect(store.toast?.tone).toBe('warning');
  expect(store.toast?.text).toContain('Canvas edits');
  store.disconnect();
});
