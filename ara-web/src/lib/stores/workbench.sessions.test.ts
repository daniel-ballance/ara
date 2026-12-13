import { beforeEach, expect, it } from 'vitest';
import { fakeServer } from './testHelpers';
import type { WorkbenchStore } from './workbench.svelte';

const harness = fakeServer();
const { server, fetchMock } = harness;
let workbench: WorkbenchStore;
beforeEach(() => { workbench = harness.workbench; });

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
  server.start = () =>
    Response.json(
      { threadId: workbench.activeThreadId, runId: server.proposed, status: 'running', queued: false },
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

  // Keep the row available until the server accepts deletion.
  expect(workbench.projectSessions.default.some((s) => s.session_id === createdId)).toBe(true);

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

it('loads sleeping project folders without waking or requesting workspace files', async () => {
  workbench.hubEnabled = true;
  workbench.projects = [{
    id: 'scratch', name: 'Chats', path: '/scratch', mode: 'chat', agent: 'py',
    is_primary: false, is_scratch: true, color: 'amber', baseUrl: '/p/scratch', workerStatus: 'stopped',
  }];
  fetchMock.mockImplementation(async (input) => {
    const path = String(input);
    server.paths.push(path);
    if (path.endsWith('/health')) return Response.json({
      status: 'sleeping', workerStatus: 'stopped', runtimeId: null, projectMode: 'chat',
    });
    if (path.includes('/sessions')) return Response.json({ sessions: [] });
    throw new Error(`Unexpected fetch ${path}`);
  });
  expect(await workbench.connectProject('scratch')).toBe(true);
  expect(server.paths).toEqual(['/p/scratch/health', '/p/scratch/sessions?limit=80']);
  await workbench.pollBackgroundProjectStatuses();
  expect(server.paths).toHaveLength(2);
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
    server.paths.push(path);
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
  expect(server.paths.indexOf('/projects')).toBeLessThan(server.paths.indexOf('/p/chat-project/context/instructions'));
  expect(server.paths.indexOf('/p/chat-project/context/instructions')).toBeLessThan(server.paths.indexOf('/projects/chat-project/wake'));
});
