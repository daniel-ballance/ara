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
