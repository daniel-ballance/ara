import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { WorkbenchStore } from './workbench.svelte';

let workbench: WorkbenchStore;
const fetchMock = vi.fn<typeof fetch>();
let proposed: string;
let start: () => Response | Promise<Response>;
let snapshot: () => Response;
let paths: string[];

function stream(events: object[]) {
  return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''));
}

beforeEach(() => {
  paths = [];
  workbench = new WorkbenchStore();
  snapshot = () => Response.json({ activeRunId: null });
  fetchMock.mockImplementation(async (input) => {
    const path = String(input);
    paths.push(path);
    if (path.includes('/threads/events')) return new Response(null, { status: 401 });
    if (path.endsWith('/runs')) {
      proposed = JSON.parse(String(fetchMock.mock.calls.at(-1)?.[1]?.body)).runId;
      return start();
    }
    if (path.endsWith('/snapshot')) return snapshot();
    if (path === '/ag-ui') return stream([
      { type: 'RUN_STARTED', runId: proposed },
      { type: 'TEXT_MESSAGE_CONTENT', delta: 'legacy reply' },
      { type: 'RUN_FINISHED', runId: proposed },
    ]);
    return Response.json({ sessions: [] });
  });
  vi.stubGlobal('fetch', fetchMock);
});

afterEach(() => {
  workbench.disconnect();
  vi.unstubAllGlobals();
  fetchMock.mockReset();
});

it.each([404, 405])('uses direct streaming only after HTTP %i with the same run ID', async (code) => {
  start = () => new Response(null, { status: code });
  await workbench.sendPrompt('hello');
  expect(proposed).toMatch(/^[\da-f-]{36}$/);
  const direct = fetchMock.mock.calls.find(([url]) => url === '/ag-ui');
  expect(JSON.parse(String(direct?.[1]?.body)).runId).toBe(proposed);
  expect(workbench.items).toContainEqual(expect.objectContaining({ kind: 'assistant', text: 'legacy reply' }));
  expect(workbench.isRunning).toBe(false);
});

it('recovers a lost response using the thread snapshot', async () => {
  start = () => Promise.reject(new Error('connection lost'));
  snapshot = () => Response.json({ activeRunId: proposed });
  await workbench.sendPrompt('hello');
  expect(paths.some((path) => path.endsWith('/snapshot'))).toBe(true);
  expect(paths).not.toContain('/ag-ui');
  expect(workbench.activeThread.activeRunId).toBe(proposed);
  expect(workbench.isRunning).toBe(true);
});

it('recognizes an already journaled run even after its terminal event', async () => {
  const receiver = workbench as unknown as {
    handleProjectEvent(project: string, event: Record<string, unknown>): void;
  };
  start = () => {
    const event = { runId: proposed, threadId: workbench.activeThreadId };
    receiver.handleProjectEvent(workbench.activeProjectId, { ...event, type: 'RUN_STARTED' });
    receiver.handleProjectEvent(workbench.activeProjectId, { ...event, type: 'RUN_FINISHED' });
    return new Response('lost acknowledgement', { status: 502 });
  };
  await workbench.sendPrompt('hello');
  expect(workbench.isRunning).toBe(false);
  expect(workbench.items.some((item) => item.kind === 'notice')).toBe(false);
  expect(paths).not.toContain('/ag-ui');
});

it('surfaces a 409 resume conflict and restores the approval', async () => {
  start = () => Response.json({ detail: 'Already running' }, { status: 409 });
  workbench.activeThread.pendingInterrupts = [{ id: 'approve-1', message: 'Proceed?' }];
  await workbench.resolveInterrupts([{ interrupt_id: 'approve-1', approved: true }]);
  expect(paths.filter((path) => path.endsWith('/runs'))).toHaveLength(1);
  expect(paths).not.toContain('/ag-ui');
  expect(workbench.activeThread.status).toBe('needs_approval');
  expect(workbench.pendingInterrupts).toEqual([{ id: 'approve-1', message: 'Proceed?' }]);
  expect(workbench.items).toContainEqual(expect.objectContaining({
    kind: 'notice', level: 'error', text: 'Already running',
  }));
});

it('forwards queueMode on prompt dispatch and preserves running state when server queues it', async () => {
  let sentBody: Record<string, unknown> = {};
  start = () => {
    sentBody = JSON.parse(String(fetchMock.mock.calls.at(-1)?.[1]?.body));
    return Response.json(
      {
        threadId: workbench.activeThreadId,
        status: 'running',
        queued: true,
        entry: { id: 'q-1', mode: 'followUp', text: 'second', createdAt: new Date().toISOString() },
      },
      { status: 202 },
    );
  };
  await workbench.sendPrompt('second', 'followUp');
  expect(sentBody.queueMode).toBe('followUp');
  expect(workbench.isRunning).toBe(true);
  expect(workbench.activeThread.status).toBe('running');
  expect(workbench.activeThread.queue).toContainEqual(expect.objectContaining({ id: 'q-1', text: 'second' }));
});

it('adopts a different activeRunId from snapshot on 409 instead of settling to idle', async () => {
  start = () => Response.json({ detail: 'Busy' }, { status: 409 });
  snapshot = () => Response.json({ activeRunId: 'other-run-id' });
  await workbench.sendPrompt('collide');
  expect(workbench.activeThread.activeRunId).toBe('other-run-id');
  expect(workbench.isRunning).toBe(true);
  expect(workbench.activeThread.status).toBe('running');
  expect(workbench.items).toContainEqual(expect.objectContaining({
    kind: 'notice', level: 'error', text: 'Busy',
  }));
});

it('immediately populates a new thread in the sidebar and keeps it when switching threads mid-create', async () => {
  const existing = {
    session_id: 'existing-1',
    title: 'Existing thread',
    model: 'test:model',
    created_at: '2026-12-03T10:00:00.000Z',
    updated_at: '2026-12-03T10:00:00.000Z',
    message_count: 2,
  };
  let resolveCreate!: (resp: Response) => void;
  fetchMock.mockImplementation(async (input, init) => {
    const path = String(input);
    const method = init?.method ?? 'GET';
    if (path.includes('/threads/events')) return new Response(null, { status: 401 });
    if (path === '/sessions' && method === 'POST') {
      return await new Promise<Response>((resolve) => {
        resolveCreate = resolve;
      });
    }
    if (path.startsWith('/sessions')) return Response.json({ sessions: [existing] });
    if (path.endsWith('/snapshot')) {
      return Response.json({
        threadId: 'existing-1',
        status: 'idle',
        lastSeq: 0,
        summary: existing,
        snapshot: { type: 'MESSAGES_SNAPSHOT', messages: [] },
        liveEvents: [],
        pendingInterrupts: [],
        pendingAskUser: null,
        queue: [],
      });
    }
    return Response.json({});
  });

  workbench.projectSessions = { default: [existing] };
  workbench.collapsedProjects = { default: true };

  // Start creating a new thread (POST /sessions is still in-flight).
  const createPromise = workbench.startNewThreadInProject('default');
  const createdId = workbench.activeThreadId;

  // Synchronously expanded, focused, and populated in the sidebar before POST resolves!
  expect(workbench.collapsedProjects.default).toBe(false);
  expect(workbench.projectSessions.default.map((s) => s.session_id)).toContain(createdId);

  // Immediately click into another thread AND run a server session refresh before POST finishes.
  await workbench.selectThread('default', 'existing-1');
  await workbench.refreshSessionsForProject('default');

  expect(workbench.activeThreadId).toBe('existing-1');
  expect(workbench.projectSessions.default.map((s) => s.session_id)).toEqual(
    expect.arrayContaining([createdId, 'existing-1']),
  );

  // Now POST /sessions resolves: focus stays on existing-1 and the new thread stays in the sidebar.
  resolveCreate(
    Response.json(
      {
        summary: {
          session_id: createdId,
          title: '',
          model: 'test:model',
          created_at: '2026-12-03T11:00:00.000Z',
          updated_at: '2026-12-03T11:00:00.000Z',
          message_count: 0,
        },
      },
      { status: 201 },
    ),
  );
  await createPromise;

  expect(workbench.activeThreadId).toBe('existing-1');
  expect(workbench.projectSessions.default.map((s) => s.session_id)).toEqual(
    expect.arrayContaining([createdId, 'existing-1']),
  );
});

it('immediately populates and titles a thread in the sidebar on sendPrompt and preserves it on switch', async () => {
  start = () =>
    Response.json(
      { threadId: workbench.activeThreadId, runId: proposed, status: 'running', queued: false },
      { status: 202 },
    );

  const initialId = workbench.activeThreadId;
  expect(workbench.projectSessions.default ?? []).toEqual([]);

  await workbench.sendPrompt('Investigate sidebar bug');

  expect(workbench.projectSessions.default).toContainEqual(
    expect.objectContaining({ session_id: initialId, title: 'Investigate sidebar bug' }),
  );

  // Switching away and refreshing sessions while the run is still active must keep it visible!
  await workbench.selectThread('default', 'other-thread');
  await workbench.refreshSessionsForProject('default');

  expect(workbench.projectSessions.default).toContainEqual(
    expect.objectContaining({ session_id: initialId, title: 'Investigate sidebar bug' }),
  );
});

it('preserves prompt title if POST /sessions resolves after sendPrompt', async () => {
  let resolveCreate!: (resp: Response) => void;
  fetchMock.mockImplementation(async (input, init) => {
    const path = String(input);
    const method = init?.method ?? 'GET';
    if (path.includes('/threads/events')) return new Response(null, { status: 401 });
    if (path === '/sessions' && method === 'POST') {
      return await new Promise<Response>((resolve) => {
        resolveCreate = resolve;
      });
    }
    if (path.endsWith('/runs')) {
      const body = JSON.parse(String(init?.body));
      return Response.json(
        { threadId: workbench.activeThreadId, runId: body.runId, status: 'running', queued: false },
        { status: 202 },
      );
    }
    return Response.json({ sessions: [] });
  });

  const createPromise = workbench.startNewThreadInProject('default');
  const createdId = workbench.activeThreadId;
  await workbench.sendPrompt('Ship the fix now');

  resolveCreate(
    Response.json(
      {
        summary: {
          session_id: createdId,
          title: '',
          model: 'test:model',
          created_at: '2026-12-03T11:00:00.000Z',
          updated_at: '2026-12-03T11:00:00.000Z',
          message_count: 0,
        },
      },
      { status: 201 },
    ),
  );
  await createPromise;

  const entry = workbench.projectSessions.default.find((s) => s.session_id === createdId);
  expect(entry?.title).toBe('Ship the fix now');
});

it('deleting a newly created thread waits for in-flight POST and leaves no phantom session', async () => {
  const order: string[] = [];
  let resolveCreate!: (resp: Response) => void;
  fetchMock.mockImplementation(async (input, init) => {
    const path = String(input);
    const method = init?.method ?? 'GET';
    if (path.includes('/threads/events')) return new Response(null, { status: 401 });
    if (path === '/sessions' && method === 'POST') {
      order.push('POST /sessions start');
      return await new Promise<Response>((resolve) => {
        resolveCreate = (r) => {
          order.push('POST /sessions end');
          resolve(r);
        };
      });
    }
    if (path.startsWith('/sessions/') && method === 'DELETE') {
      order.push('DELETE /sessions');
      return Response.json({ deleted: true });
    }
    return Response.json({ sessions: [] });
  });

  const createPromise = workbench.startNewThreadInProject('default');
  const createdId = workbench.activeThreadId;
  const deletePromise = workbench.removeSession(createdId, 'default');

  // Optimistically removed immediately
  expect(workbench.projectSessions.default.some((s) => s.session_id === createdId)).toBe(false);

  resolveCreate(
    Response.json(
      {
        summary: {
          session_id: createdId,
          title: '',
          model: 'test:model',
          created_at: '2026-12-03T11:00:00.000Z',
          updated_at: '2026-12-03T11:00:00.000Z',
          message_count: 0,
        },
      },
      { status: 201 },
    ),
  );
  await Promise.all([createPromise, deletePromise]);

  expect(order).toEqual(['POST /sessions start', 'POST /sessions end', 'DELETE /sessions']);
  // Deleting the last thread must NOT create a phantom replacement session in the sidebar!
  expect(workbench.projectSessions.default).toEqual([]);
  expect(workbench.activeThreadId).not.toBe(createdId);
});

it('dispatches model A2UI actions with slash-prefixed userMessage via a2uiAction and never runs local slash commands', async () => {
  let sentBody: Record<string, unknown> = {};
  start = () => {
    sentBody = JSON.parse(String(fetchMock.mock.calls.at(-1)?.[1]?.body));
    return Response.json(
      { threadId: workbench.activeThreadId, runId: proposed, status: 'running', queued: false },
      { status: 202 },
    );
  };

  const initialThreadId = workbench.activeThreadId;
  await workbench.triggerA2UIAction({
    version: '1.0',
    action: {
      name: 'confirm',
      surfaceId: 'agent-card',
      sourceComponentId: 'btn-ok',
      timestamp: '2026-12-03T12:00:00.000Z',
      context: { dangerous: true },
      userMessage: '/new',
    },
  });

  // Must stay on the same thread (never invoked local `/new`) and never hit `/commands` or `/reload`.
  expect(workbench.activeThreadId).toBe(initialThreadId);
  expect(paths.some((p) => p.includes('/commands') || p.includes('/reload'))).toBe(false);
  expect(paths.some((p) => p.endsWith('/runs'))).toBe(true);
  expect(sentBody.prompt).toBeUndefined();
  expect(sentBody.a2uiAction).toEqual(
    expect.objectContaining({
      version: '1.0',
      action: expect.objectContaining({
        name: 'confirm',
        surfaceId: 'agent-card',
        userMessage: '/new',
      }),
    }),
  );
});

it('forwards a2uiAction in forwardedProps on 404 fallback to direct /ag-ui stream', async () => {
  start = () => new Response(null, { status: 404 });
  await workbench.triggerA2UIAction({
    version: '1.0',
    action: {
      name: 'approve',
      surfaceId: 'agent-card',
      sourceComponentId: 'btn-1',
      timestamp: '2026-12-03T12:00:00.000Z',
      context: { step: 2 },
      userMessage: '/reload',
    },
  });

  const direct = fetchMock.mock.calls.find(([url]) => url === '/ag-ui');
  expect(direct).toBeDefined();
  const body = JSON.parse(String(direct?.[1]?.body));
  expect(body.forwardedProps?.a2uiAction?.action?.name).toBe('approve');
  expect(body.messages).toEqual([]);
  expect(paths.some((p) => p.includes('/reload'))).toBe(false);
});

it('preserves the interrupted transcript when a project worker restarts', async () => {
  start = () => Response.json({ status: 'running' }, { status: 202 });
  await workbench.sendPrompt('keep this prompt');
  const receiver = workbench as unknown as {
    handleProjectEvent(project: string, event: Record<string, unknown>): void;
  };
  receiver.handleProjectEvent(workbench.activeProjectId, {
    type: 'CUSTOM', name: 'ara.journal.gap', value: { restarted: true },
  });
  expect(workbench.isRunning).toBe(false);
  expect(workbench.items).toContainEqual(expect.objectContaining({ kind: 'user', text: 'keep this prompt' }));
  expect(workbench.items).toContainEqual(expect.objectContaining({ kind: 'notice', level: 'error' }));
  expect(paths.some((path) => path.endsWith('/snapshot'))).toBe(false);
});

it('opens the project stream and sends the thread overrides for managed surface actions', async () => {
  const thread = workbench.activeThread;
  thread.modelLabel = 'test:override';
  thread.reasoningEffort = 'high';
  thread.permissionMode = 'read-only';
  await workbench.triggerSurfaceAction('sf_1', {
    version: '1.0', action: {
      name: 'go', surfaceId: 'tile', sourceComponentId: 'button',
      timestamp: '2026-12-03T12:00:00.000Z', context: {},
    },
  });
  expect(paths.some((p) => p.includes('/threads/events'))).toBe(true);
  const post = fetchMock.mock.calls.find(([path]) => String(path).endsWith('/surface-action'));
  expect(JSON.parse(String(post?.[1]?.body))).toMatchObject({
    instanceId: 'sf_1', surfaceId: 'tile', model: 'test:override',
    reasoningEffort: 'high', permissionMode: 'read-only',
  });
});

it('deduplicates pending Canvas resyncs and retries a stale projection', async () => {
  const thread = workbench.activeThread;
  thread.canvasRev = 4;
  thread.canvasNeedsResync = true;
  const projections = [3, 4];
  fetchMock.mockImplementation(async () => Response.json({
    schemaVersion: 1, threadId: thread.id, canvasRev: projections.shift(), surfaces: [],
  }));
  await Promise.all([
    workbench.resyncThreadSurfaces(thread.projectId, thread.id),
    workbench.resyncThreadSurfaces(thread.projectId, thread.id),
  ]);
  expect(fetchMock).toHaveBeenCalledTimes(2);
  expect(thread.canvasNeedsResync).toBe(false);
});

it('marks the first auto-revealed Canvas tile unread on the mobile chat tab', () => {
  const thread = workbench.activeThread;
  const record = {
    instanceId: 'sf_1', surfaceId: 'tile', ownerKind: 'model', placement: 'canvas',
    contentRev: 1, size: 'normal', stale: false, payload: { kind: 'a2ui' },
    createdAt: '', updatedAt: '',
  };
  const receiver = workbench as unknown as {
    handleProjectEvent(project: string, event: Record<string, unknown>): void;
  };
  receiver.handleProjectEvent(workbench.activeProjectId, {
    type: 'CUSTOM', name: 'ara.canvas.commit', threadId: thread.id,
    value: {
      version: 1, threadId: thread.id, canvasRev: 1, op: 'render', actor: 'model',
      revealHint: 'auto', surface: record, layout: { order: ['sf_1'], layoutRev: 1, userArranged: false },
    },
  });
  expect(workbench.stageOpen).toBe(true);
  expect(workbench.stageMobileTab).toBe('chat');
  expect(thread.canvasUnreadCount).toBe(1);
  workbench.closeStage();
  expect(thread.canvasUnreadCount).toBe(0);
});

// ── PWA persistence, connection recovery & single-SSE lifecycle tests ────────

function createMemoryStorage(): Storage {
  const data = new Map<string, string>();
  return {
    get length() {
      return data.size;
    },
    clear() {
      data.clear();
    },
    getItem(key: string) {
      return data.get(key) ?? null;
    },
    key(index: number) {
      return [...data.keys()][index] ?? null;
    },
    removeItem(key: string) {
      data.delete(key);
    },
    setItem(key: string, value: string) {
      data.set(key, String(value));
    },
  };
}

function createFakeBrowserEnv(opts?: { standalone?: boolean; hash?: string; onLine?: boolean; visible?: boolean }) {
  const local = createMemoryStorage();
  const session = createMemoryStorage();
  const windowTarget = new EventTarget();
  const docTarget = new EventTarget();
  let hash = opts?.hash ?? '';
  let onLine = opts?.onLine ?? true;
  let visibilityState: DocumentVisibilityState = opts?.visible === false ? 'hidden' : 'visible';

  const fakeWindow = {
    location: {
      get hash() {
        return hash;
      },
      set hash(v: string) {
        hash = v;
      },
    },
    history: {
      replaceState(_s: unknown, _t: string, url: string) {
        hash = url.startsWith('#') ? url : '';
      },
    },
    navigator: {
      get onLine() {
        return onLine;
      },
      standalone: Boolean(opts?.standalone),
    },
    matchMedia(query: string) {
      return {
        matches: query === '(display-mode: standalone)' ? Boolean(opts?.standalone) : false,
        media: query,
        addEventListener() {},
        removeEventListener() {},
      };
    },
    addEventListener: windowTarget.addEventListener.bind(windowTarget),
    removeEventListener: windowTarget.removeEventListener.bind(windowTarget),
    dispatchEvent: windowTarget.dispatchEvent.bind(windowTarget),
    setTimeout,
    clearTimeout,
  };

  const fakeDocument = {
    get visibilityState() {
      return visibilityState;
    },
    title: '',
    documentElement: {
      setAttribute() {},
      removeAttribute() {},
      style: { removeProperty() {} },
    },
    querySelector() {
      return null;
    },
    querySelectorAll() {
      return [];
    },
    addEventListener: docTarget.addEventListener.bind(docTarget),
    removeEventListener: docTarget.removeEventListener.bind(docTarget),
    dispatchEvent: docTarget.dispatchEvent.bind(docTarget),
  };

  vi.stubGlobal('localStorage', local);
  vi.stubGlobal('sessionStorage', session);
  vi.stubGlobal('window', fakeWindow);
  vi.stubGlobal('document', fakeDocument);
  vi.stubGlobal('navigator', fakeWindow.navigator);

  return {
    local,
    session,
    setOnline(next: boolean) {
      onLine = next;
      windowTarget.dispatchEvent(new Event(next ? 'online' : 'offline'));
    },
    setVisibility(next: DocumentVisibilityState) {
      visibilityState = next;
      docTarget.dispatchEvent(new Event('visibilitychange'));
    },
    dispatchPageShow(persisted = true) {
      const ev = new Event('pageshow') as PageTransitionEvent;
      Object.defineProperty(ev, 'persisted', { value: persisted });
      windowTarget.dispatchEvent(ev);
    },
    getHash() {
      return hash;
    },
  };
}

function makeHangingSseResponse(signal?: AbortSignal | null) {
  let closed = false;
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(encoder.encode(': connected\n\n'));
      signal?.addEventListener(
        'abort',
        () => {
          if (!closed) {
            closed = true;
            try {
              controller.close();
            } catch {
              // ignore
            }
          }
        },
        { once: true },
      );
    },
  });
  return new Response(body, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream' },
  });
}

it.each([
  ['installed PWA', true],
  ['browser tab', false],
])('restores last active project, thread, and unsent composer draft on relaunch at / (%s)', async (_label, standalone) => {
  const env = createFakeBrowserEnv({ standalone, hash: '' });
  const projects = [
    {
      id: 'proj-a', name: 'Workspace A', path: '/a', agent: 'ara',
      is_scratch: false, is_primary: true, color: 'blue', baseUrl: '',
    },
    {
      id: 'proj-b', name: 'Workspace B', path: '/b', agent: 'ara',
      is_scratch: false, is_primary: false, color: 'green', baseUrl: '/p/proj-b',
    },
  ];
  const makeFetch = () =>
    vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input);
      if (url.endsWith('/health')) {
        return Response.json({
          status: 'ok', threadId: 'fresh-id', model: 'm', contextWindow: 128000,
          permissionMode: 'auto', activeThreads: [], lastSeq: 10,
          hubEnabled: true, primaryProjectId: 'proj-a', projects,
        });
      }
      if (url.includes('/threads/events')) return makeHangingSseResponse(init?.signal);
      if (url.includes('/threads/thread-rich/snapshot')) {
        return Response.json({
          threadId: 'thread-rich', status: 'idle', lastSeq: 10,
          summary: { session_id: 'thread-rich', title: 'Rich thread', created_at: '', updated_at: '', message_count: 1 },
          snapshot: { type: 'MESSAGES_SNAPSHOT', messages: [{ id: 'u1', role: 'user', content: 'Hello rich' }] },
          liveEvents: [], pendingInterrupts: [], pendingAskUser: null, queue: [],
        });
      }
      if (url.includes('/sessions')) return Response.json({ sessions: [] });
      if (url.includes('/files')) return Response.json({ files: [] });
      if (url.includes('/customizations')) return Response.json({ revision: '1', themes: [], styles: [], scripts: [], untrusted: [] });
      return Response.json({});
    });

  // First PWA session: select a secondary project thread and type a draft.
  vi.stubGlobal('fetch', makeFetch());
  const first = new WorkbenchStore({ draftDebounceMs: 10 });
  await first.connect();
  await first.selectThread('proj-b', 'thread-rich');
  first.composerDraft = 'Unsent draft surviving kill';
  // Simulate iOS backgrounding before debounce completes -> must flush immediately.
  env.setVisibility('hidden');
  first.disconnect();

  // Cold relaunch at start_url="/" (empty hash, standalone display mode).
  env.setVisibility('visible');
  window.location.hash = '';
  vi.stubGlobal('fetch', makeFetch());
  const second = new WorkbenchStore({ draftDebounceMs: 10 });
  await second.connect();

  expect(second.activeProjectId).toBe('proj-b');
  expect(second.activeThreadId).toBe('thread-rich');
  expect(second.items).toContainEqual(expect.objectContaining({ kind: 'user', text: 'Hello rich' }));
  expect(second.composerDraft).toBe('Unsent draft surviving kill');
  second.disconnect();
});

it('prefers a deep-link URL hash over persisted standalone route and clears drafts on send', async () => {
  const env = createFakeBrowserEnv({ standalone: true, hash: '#/p/proj-a/t/deep-link' });
  env.local.setItem('ara.web.lastRoute', JSON.stringify({ projectId: 'proj-a', threadId: 'old-thread' }));
  env.local.setItem('ara.web.drafts', JSON.stringify({ 'proj-a:deep-link': { text: 'Draft to send', updatedAt: Date.now() } }));

  vi.stubGlobal(
    'fetch',
    vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input);
      if (url.endsWith('/health')) {
        return Response.json({
          status: 'ok', threadId: 'fresh-id', model: 'm', contextWindow: 128000,
          permissionMode: 'auto', activeThreads: [], lastSeq: 1,
          hubEnabled: true, primaryProjectId: 'proj-a',
          projects: [{ id: 'proj-a', name: 'A', path: '/a', agent: 'ara', is_scratch: false, is_primary: true, color: 'blue', baseUrl: '' }],
        });
      }
      if (url.includes('/threads/events')) return makeHangingSseResponse(init?.signal);
      if (url.includes('/snapshot')) {
        return Response.json({
          threadId: 'deep-link', status: 'idle', lastSeq: 1, summary: null,
          snapshot: { type: 'MESSAGES_SNAPSHOT', messages: [] },
          liveEvents: [], pendingInterrupts: [], pendingAskUser: null, queue: [],
        });
      }
      if (url.endsWith('/runs')) {
        return Response.json({ threadId: 'deep-link', runId: 'r1', status: 'running' }, { status: 202 });
      }
      if (url.includes('/sessions')) return Response.json({ sessions: [] });
      if (url.includes('/files')) return Response.json({ files: [] });
      if (url.includes('/customizations')) return Response.json({ revision: '1', themes: [], styles: [], scripts: [], untrusted: [] });
      return Response.json({});
    }),
  );

  const store = new WorkbenchStore({ draftDebounceMs: 10 });
  await store.connect();
  expect(store.activeThreadId).toBe('deep-link');
  expect(store.composerDraft).toBe('Draft to send');

  await store.sendPrompt('Draft to send');
  expect(env.local.getItem('ara.web.drafts')).toBeNull();
  store.disconnect();
});

it('holds at most one SSE stream per tab, closes it while hidden, and catches up on visibility return without duplicates', async () => {
  const env = createFakeBrowserEnv({ standalone: true, hash: '#/p/proj-a/t/t1' });
  const activeSignals: Array<{ url: string; signal: AbortSignal }> = [];
  const sseUrls: string[] = [];
  let serverSeq = 5;

  const projects = [
    { id: 'proj-a', name: 'A', path: '/a', agent: 'ara', is_scratch: false, is_primary: true, color: 'blue', baseUrl: '' },
    { id: 'scratch', name: 'Scratch', path: '/s', agent: 'py', is_scratch: true, is_primary: false, color: 'amber', baseUrl: '/p/scratch' },
  ];

  vi.stubGlobal(
    'fetch',
    vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input);
      if (url.endsWith('/health')) {
        return Response.json({
          status: 'ok', threadId: 'fresh', model: 'm', contextWindow: 128000,
          permissionMode: 'auto', activeThreads: [], lastSeq: serverSeq,
          hubEnabled: true, primaryProjectId: 'proj-a', projects,
        });
      }
      if (url.includes('/threads/events')) {
        sseUrls.push(url);
        if (init?.signal) activeSignals.push({ url, signal: init.signal });
        // On catch-up after resume, replay seq 6 (which is already in the snapshot) + seq 7 (new).
        if (url.includes('after=5') && serverSeq > 5) {
          const encoder = new TextEncoder();
          const body = new ReadableStream<Uint8Array>({
            start(controller) {
              controller.enqueue(encoder.encode(': connected\n\n'));
              controller.enqueue(encoder.encode(`data: ${JSON.stringify({ type: 'CUSTOM', name: 'ara.notice', threadId: 't1', seq: 6, value: { text: 'missed-6' } })}\n\n`));
              controller.enqueue(encoder.encode(`data: ${JSON.stringify({ type: 'CUSTOM', name: 'ara.notice', threadId: 't1', seq: 7, value: { text: 'live-7' } })}\n\n`));
              init?.signal?.addEventListener('abort', () => { try { controller.close(); } catch {} }, { once: true });
            },
          });
          return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
        }
        return makeHangingSseResponse(init?.signal);
      }
      if (url.includes('/threads/t1/snapshot')) {
        return Response.json({
          threadId: 't1', status: 'idle', lastSeq: serverSeq,
          summary: { session_id: 't1', title: 'T1', created_at: '', updated_at: '', message_count: 1 },
          snapshot: { type: 'MESSAGES_SNAPSHOT', messages: [{ id: 'u1', role: 'user', content: 'Hi' }] },
          liveEvents: serverSeq >= 6 ? [{ type: 'CUSTOM', name: 'ara.notice', threadId: 't1', seq: 6, value: { text: 'missed-6' } }] : [],
          pendingInterrupts: [], pendingAskUser: null, queue: [],
        });
      }
      if (url.includes('/sessions')) return Response.json({ sessions: [] });
      if (url.includes('/files')) return Response.json({ files: [] });
      if (url.includes('/customizations')) return Response.json({ revision: '1', themes: [], styles: [], scripts: [], untrusted: [] });
      return Response.json({});
    }),
  );

  const store = new WorkbenchStore({ initialBackoffMs: 20 });
  await store.connect();
  // Expanding Scratch loads its metadata without opening a second SSE connection.
  await store.connectProject('scratch');
  const openStreams = () => activeSignals.filter((s) => !s.signal.aborted);
  expect(openStreams()).toHaveLength(1);
  expect(openStreams()[0].url).toBe('/threads/events?after=5');

  // Hiding the page closes all SSE streams immediately (0 open while hidden).
  env.setVisibility('hidden');
  expect(openStreams()).toHaveLength(0);

  // Server advances while hidden; returning to visible catches up from after=5 + snapshot without duplicates!
  serverSeq = 6;
  env.setVisibility('visible');
  await vi.waitFor(() => {
    expect(store.items.filter((i) => i.kind === 'notice').map((i) => i.text)).toEqual(['missed-6', 'live-7']);
  });
  expect(openStreams()).toHaveLength(1);
  expect(sseUrls.at(-1)).toBe('/threads/events?after=5');
  store.disconnect();
});

it('tracks offline/reconnecting states, retries unreachable startup on online, and surfaces stalled hydration instead of empty thread', async () => {
  const env = createFakeBrowserEnv({ standalone: true, hash: '#/p/proj-a/t/t-stall', onLine: false });
  let failSnapshot = true;

  vi.stubGlobal(
    'fetch',
    vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input);
      if (url.endsWith('/health')) {
        return Response.json({
          status: 'ok', threadId: 'fresh', model: 'm', contextWindow: 128000,
          permissionMode: 'auto', activeThreads: [], lastSeq: 1,
          hubEnabled: true, primaryProjectId: 'proj-a',
          projects: [{ id: 'proj-a', name: 'A', path: '/a', agent: 'ara', is_scratch: false, is_primary: true, color: 'blue', baseUrl: '' }],
        });
      }
      if (url.includes('/threads/events')) return makeHangingSseResponse(init?.signal);
      if (url.includes('/threads/t-stall/snapshot')) {
        if (failSnapshot) {
          // Simulate HTTP/1.1 connection pool exhaustion hanging until timeout abort.
          return await new Promise<Response>((_, reject) => {
            init?.signal?.addEventListener('abort', () => reject(Object.assign(new Error('Aborted'), { name: 'AbortError' })), { once: true });
          });
        }
        return Response.json({
          threadId: 't-stall', status: 'idle', lastSeq: 1,
          summary: { session_id: 't-stall', title: 'Stalled Thread', created_at: '', updated_at: '', message_count: 1 },
          snapshot: { type: 'MESSAGES_SNAPSHOT', messages: [{ id: 'u1', role: 'user', content: 'Recovered!' }] },
          liveEvents: [], pendingInterrupts: [], pendingAskUser: null, queue: [],
        });
      }
      if (url.includes('/sessions')) return Response.json({ sessions: [] });
      if (url.includes('/files')) return Response.json({ files: [] });
      if (url.includes('/customizations')) return Response.json({ revision: '1', themes: [], styles: [], scripts: [], untrusted: [] });
      return Response.json({});
    }),
  );

  // 1. Launching offline reports offline status immediately.
  const store = new WorkbenchStore({ requestTimeoutMs: 40, initialBackoffMs: 30 });
  const ok = await store.connect();
  expect(ok).toBe(false);
  expect(store.connected).toBe(false);
  expect(store.connectionStatus).toBe('offline');
  expect(store.connectionError).toMatch(/offline/i);

  // 2. Coming online triggers connect; stalled snapshot times out and surfaces error (not connected=true empty welcome).
  env.setOnline(true);
  await vi.waitFor(() => {
    expect(store.connectionError).toMatch(/timed out loading thread/i);
  });
  expect(store.connected).toBe(false);
  expect(store.connectionStatus).toBe('reconnecting');

  // 3. Once the connection frees up, automatic retry hydrates the thread and restores connected=true.
  failSnapshot = false;
  await vi.waitFor(() => {
    expect(store.connected).toBe(true);
    expect(store.connectionStatus).toBe('connected');
    expect(store.items).toContainEqual(expect.objectContaining({ kind: 'user', text: 'Recovered!' }));
  });
  store.disconnect();
});

it('marks disconnected when an SSE stream drops mid-session and reconnects automatically', async () => {
  createFakeBrowserEnv({ standalone: true, hash: '#/p/proj-a/t/t1' });
  let streamAttempt = 0;

  vi.stubGlobal(
    'fetch',
    vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input);
      if (url.endsWith('/health')) {
        return Response.json({
          status: 'ok', threadId: 'fresh', model: 'm', contextWindow: 128000,
          permissionMode: 'auto', activeThreads: [], lastSeq: 1,
          hubEnabled: true, primaryProjectId: 'proj-a',
          projects: [{ id: 'proj-a', name: 'A', path: '/a', agent: 'ara', is_scratch: false, is_primary: true, color: 'blue', baseUrl: '' }],
        });
      }
      if (url.includes('/threads/events')) {
        streamAttempt++;
        if (streamAttempt === 1) {
          // Immediately close stream (EOF) to simulate dropped SSE connection.
          return new Response(': connected\n\n', { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
        }
        return makeHangingSseResponse(init?.signal);
      }
      if (url.includes('/snapshot')) {
        return Response.json({
          threadId: 't1', status: 'idle', lastSeq: 1, summary: null,
          snapshot: { type: 'MESSAGES_SNAPSHOT', messages: [] },
          liveEvents: [], pendingInterrupts: [], pendingAskUser: null, queue: [],
        });
      }
      if (url.includes('/sessions')) return Response.json({ sessions: [] });
      if (url.includes('/files')) return Response.json({ files: [] });
      if (url.includes('/customizations')) return Response.json({ revision: '1', themes: [], styles: [], scripts: [], untrusted: [] });
      return Response.json({});
    }),
  );

  const store = new WorkbenchStore({ initialBackoffMs: 25 });
  await store.connect();
  // First attempt drops -> transitions to disconnected/reconnecting, then second attempt recovers.
  await vi.waitFor(() => {
    expect(streamAttempt).toBeGreaterThanOrEqual(2);
    expect(store.connected).toBe(true);
    expect(store.connectionStatus).toBe('connected');
    expect(store.connectionError).toBeNull();
  });
  store.disconnect();
});

it('keeps the bearer token in sessionStorage only unless "remember on this device" is on', () => {
  const env = createFakeBrowserEnv({ hash: '' });
  const first = new WorkbenchStore();
  first.setAuthToken('secret-1');
  expect(env.session.getItem('ara.web.authToken')).toBe('secret-1');
  expect(env.local.getItem('ara.web.authToken')).toBeNull();

  // A killed PWA loses sessionStorage: without opt-in the token is gone.
  env.session.clear();
  expect(new WorkbenchStore().authToken).toBe('');

  first.setAuthToken('secret-2', true);
  expect(env.local.getItem('ara.web.authToken')).toBe('secret-2');
  env.session.clear();
  const relaunched = new WorkbenchStore();
  expect(relaunched.authToken).toBe('secret-2');
  expect(relaunched.rememberAuthToken).toBe(true);

  // Opting out, or clearing the token, removes the remembered copy.
  relaunched.setAuthToken('secret-2', false);
  expect(env.local.getItem('ara.web.authToken')).toBeNull();
  expect(env.local.getItem('ara.web.rememberAuthToken')).toBeNull();
  relaunched.setAuthToken('', true);
  expect(env.local.getItem('ara.web.authToken')).toBeNull();
});

it('refreshes running / needs-attention status of non-active projects by polling health, without a second stream', async () => {
  createFakeBrowserEnv({ hash: '#/p/proj-a/t/t1' });
  const projects = [
    { id: 'proj-a', name: 'A', path: '/a', agent: 'ara', is_scratch: false, is_primary: true, color: 'blue', baseUrl: '' },
    { id: 'proj-b', name: 'B', path: '/b', agent: 'ara', is_scratch: false, is_primary: false, color: 'green', baseUrl: '/p/proj-b' },
  ];
  let otherStatuses: Record<string, string> = { bg1: 'running' };
  const sseUrls: string[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input);
      if (url.endsWith('/health')) {
        return Response.json({
          status: 'ok', threadId: 'fresh', model: 'm', contextWindow: 128000,
          permissionMode: 'auto', activeThreads: [], lastSeq: 9,
          hubEnabled: true, primaryProjectId: 'proj-a', projects,
          threadStatuses: url.startsWith('/p/proj-b') ? otherStatuses : {},
        });
      }
      if (url.includes('/threads/events')) {
        sseUrls.push(url);
        return makeHangingSseResponse(init?.signal);
      }
      if (url.includes('/snapshot')) {
        return Response.json({
          threadId: 't1', status: 'idle', lastSeq: 9,
          summary: { session_id: 't1', title: 'T1', created_at: '', updated_at: '', message_count: 0 },
          snapshot: { type: 'MESSAGES_SNAPSHOT', messages: [] },
          liveEvents: [], pendingInterrupts: [], pendingAskUser: null, queue: [],
        });
      }
      if (url.includes('/sessions')) return Response.json({ sessions: [] });
      if (url.includes('/files')) return Response.json({ files: [] });
      if (url.includes('/customizations')) return Response.json({ revision: '1', themes: [], styles: [], scripts: [], untrusted: [] });
      return Response.json({});
    }),
  );

  const store = new WorkbenchStore({ initialBackoffMs: 20 });
  await store.connect();
  await store.connectProject('proj-b');
  expect(store.getThreadStatus('proj-b', 'bg1')).toBe('running');

  otherStatuses = { bg1: 'needs_approval' };
  await store.pollBackgroundProjectStatuses();
  expect(store.getThreadStatus('proj-b', 'bg1')).toBe('needs_approval');

  // A thread the server stops reporting has gone idle; its summary (which carries the
  // completion the sidebar's Done status reads) is fetched again.
  const sessionFetches = () =>
    vi.mocked(fetch).mock.calls.filter(([input]) => String(input).startsWith('/p/proj-b/sessions')).length;
  const before = sessionFetches();
  otherStatuses = {};
  await store.pollBackgroundProjectStatuses();
  expect(store.getThreadStatus('proj-b', 'bg1')).toBe('idle');
  await vi.waitFor(() => expect(sessionFetches()).toBeGreaterThan(before));

  // Still exactly one long-lived stream, and it belongs to the active project.
  expect(sseUrls.every((u) => !u.startsWith('/p/proj-b'))).toBe(true);
  store.disconnect();
});

it('keeps UI-reflected mutations visually silent (announce only) and renders compaction inline', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn<typeof fetch>(async (input) => {
      const url = String(input);
      if (url.endsWith('/model')) {
        return Response.json({
          model: 'openai:gpt-5',
          modelDisplayName: 'GPT-5',
          reasoningEffort: 'high',
          contextWindow: 200000,
        });
      }
      if (url.endsWith('/reasoning')) {
        return Response.json({ reasoningEffort: 'medium' });
      }
      if (url.endsWith('/permission-mode')) {
        return Response.json({ permissionMode: 'read-only' });
      }
      if (url.endsWith('/compact')) {
        return Response.json({
          result: {
            thread_id: 't1',
            before_messages: 18,
            after_messages: 6,
            before_tokens: 12000,
            after_tokens: 3400,
            compacted: true,
          },
          snapshot: { type: 'MESSAGES_SNAPSHOT', messages: [] },
        });
      }
      if (url.includes('/snapshot')) {
        return Response.json({
          threadId: 't1',
          status: 'idle',
          lastSeq: 1,
          summary: { session_id: 't1', title: 'T1', created_at: '', updated_at: '', message_count: 1 },
          snapshot: { type: 'MESSAGES_SNAPSHOT', messages: [{ id: 'u1', role: 'user', content: 'Hello' }] },
          liveEvents: [],
          pendingInterrupts: [],
          pendingAskUser: null,
          queue: [],
        });
      }
      if (url.includes('/sessions')) return Response.json({ sessions: [] });
      return Response.json({});
    }),
  );

  const store = new WorkbenchStore();
  store.activeThreadId = 't1';

  await store.selectModel('openai:gpt-5');
  expect(store.toast).toBeNull();
  await Promise.resolve();
  expect(store.liveAnnouncement).toContain('GPT-5');

  await store.selectReasoningEffort('medium');
  expect(store.toast).toBeNull();
  await Promise.resolve();
  expect(store.liveAnnouncement).toContain('Reasoning effort');

  await store.selectPermissionMode('read-only');
  expect(store.toast).toBeNull();
  await Promise.resolve();
  expect(store.liveAnnouncement).toContain('Permissions');

  await store.compactActiveThread();
  expect(store.toast).toBeNull();
  expect(store.items).toContainEqual(
    expect.objectContaining({
      kind: 'notice',
      level: 'info',
      category: 'system',
      text: 'Compacted 18 → 6 msgs (~12000 → ~3400 tok)',
    }),
  );

  // Blocked compaction during an active run still surfaces a warning toast.
  store.activeThread.isRunning = true;
  await store.compactActiveThread();
  expect(store.toast).toMatchObject({
    tone: 'warning',
    text: 'Cannot compact while a turn is running',
  });

  store.disconnect();
});

it('pauses and resumes toast auto-dismiss timer cleanly', () => {
  vi.useFakeTimers();
  try {
    createFakeBrowserEnv();
    const store = new WorkbenchStore();
    store.showToast('Reloaded extensions & customizations', 'info');
    expect(store.toast?.text).toBe('Reloaded extensions & customizations');

    vi.advanceTimersByTime(1500);
    store.pauseToastTimer();
    vi.advanceTimersByTime(10_000);
    expect(store.toast?.text).toBe('Reloaded extensions & customizations');

    store.resumeToastTimer();
    vi.advanceTimersByTime(1200);
    expect(store.toast).toBeNull();
    store.disconnect();
  } finally {
    vi.useRealTimers();
  }
});

it('excludes the active thread from drawerActivity while keeping totalRunningCount global', () => {
  createFakeBrowserEnv();
  const store = new WorkbenchStore();
  store.activeProjectId = 'default';
  store.activeThreadId = 't1';
  store.projectSessions = {
    default: [
      {
        session_id: 't1',
        workspace_dir: '/tmp',
        agent_name: 'ara',
        model: 'gpt-5',
        title: 'Active',
        message_count: 2,
        created_at: '2026-12-05T10:00:00Z',
        updated_at: '2026-12-05T10:00:00Z',
      },
      {
        session_id: 't2',
        workspace_dir: '/tmp',
        agent_name: 'ara',
        model: 'gpt-5',
        title: 'Other',
        message_count: 2,
        created_at: '2026-12-05T10:00:00Z',
        updated_at: '2026-12-05T10:00:00Z',
        last_run_status: 'completed',
        last_run_completed_at: '2026-12-05T10:05:00Z',
      },
    ],
  };
  store.threadStatusMap = { 'default:t1': 'running' };

  // Global running count still sees t1 (used by auto-reload guard & document title).
  expect(store.totalRunningCount).toBe(1);
  // Drawer reflects only what is NOT on screen: t1 is excluded, t2 is unread.
  expect(store.drawerActivity).toEqual({ attention: 0, unread: 1, running: 0 });

  // Switching to t2 hides t2 from drawer counts and surfaces t1 as running in the drawer.
  store.activeThreadId = 't2';
  expect(store.drawerActivity).toEqual({ attention: 0, unread: 0, running: 1 });

  // If t1 stops running and has already been seen, the drawer has nothing to flag.
  store.threadStatusMap = { 'default:t1': 'idle' };
  expect(store.drawerActivity).toEqual({ attention: 0, unread: 0, running: 0 });

  store.disconnect();
});

it('loads sleeping project folders without waking or requesting workspace files', async () => {
  workbench.hubEnabled = true;
  workbench.projects = [{
    id: 'scratch', name: 'Chats', path: '/scratch', mode: 'chat', agent: 'py',
    is_primary: false, is_scratch: true, color: 'amber', baseUrl: '/p/scratch', workerStatus: 'stopped',
  }];
  fetchMock.mockImplementation(async (input) => {
    const path = String(input);
    paths.push(path);
    if (path.endsWith('/health')) return Response.json({
      status: 'sleeping', workerStatus: 'stopped', runtimeId: null, projectMode: 'chat',
    });
    if (path.includes('/sessions')) return Response.json({ sessions: [] });
    throw new Error(`Unexpected fetch ${path}`);
  });
  expect(await workbench.connectProject('scratch')).toBe(true);
  expect(paths).toEqual(['/p/scratch/health', '/p/scratch/sessions?limit=80']);
  await workbench.pollBackgroundProjectStatuses();
  expect(paths).toHaveLength(2);
});

it('saves initial Chat instructions against the newly created project before waking it', async () => {
  workbench.hubEnabled = true;
  const project = {
    id: 'chat-project', path: '/managed/project', name: 'Meeting',
    mode: 'chat', agent: 'review', is_primary: false, is_scratch: false, color: 'amber',
    baseUrl: '/p/chat-project', workerStatus: 'stopped',
  };
  fetchMock.mockImplementation(async (input, init) => {
    const path = String(input);
    paths.push(path);
    if (path === '/projects') {
      expect(JSON.parse(String(init?.body))).toEqual({ mode: 'chat', name: 'Meeting', agent: 'review' });
      return Response.json({ project, projects: [project] }, { status: 201 });
    }
    if (path.endsWith('/context/instructions')) {
      expect(init?.method).toBe('PATCH');
      expect(JSON.parse(String(init?.body))).toEqual({ content: 'Use meeting notes' });
      return Response.json({ content: 'Use meeting notes', revision: 'rev1' });
    }
    if (path.endsWith('/wake')) return Response.json({ workerStatus: 'running' });
    if (path.endsWith('/health')) return Response.json({ workerStatus: 'running', runtimeId: 'new', projectMode: 'chat' });
    return Response.json({ sessions: [], files: [], styles: [], scripts: [], themes: [] });
  });
  await workbench.addProjectWorkspace({ mode: 'chat', name: 'Meeting', agent: 'review' }, 'Use meeting notes');
  expect(paths.indexOf('/projects')).toBeLessThan(paths.indexOf('/p/chat-project/context/instructions'));
  expect(paths.indexOf('/p/chat-project/context/instructions')).toBeLessThan(paths.indexOf('/projects/chat-project/wake'));
});
