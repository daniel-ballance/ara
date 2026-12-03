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
