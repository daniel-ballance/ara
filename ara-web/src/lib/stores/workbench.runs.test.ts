import { JOURNAL_GAP_EVENT_NAME } from '../protocol';
import { beforeEach, expect, it, vi } from 'vitest';
import { fakeServer, stream } from './testHelpers';
import { WorkbenchStore } from './workbench.svelte';

const harness = fakeServer();
const { server, fetchMock, enableJournal, publish } = harness;
let workbench: WorkbenchStore;
beforeEach(() => { workbench = harness.workbench; });

it.each([404, 405])('uses direct streaming only after HTTP %i with the same run ID', async (code) => {
  server.start = () => new Response(null, { status: code });
  await workbench.sendPrompt('hello');
  expect(server.proposed).toMatch(/^[\da-f-]{36}$/);
  const direct = fetchMock.mock.calls.find(([url]) => url === '/ag-ui');
  expect(JSON.parse(String(direct?.[1]?.body)).runId).toBe(server.proposed);
  expect(workbench.items).toContainEqual(expect.objectContaining({ kind: 'assistant', text: 'legacy reply' }));
  expect(workbench.isRunning).toBe(false);
});

it('recovers a lost response using the thread snapshot', async () => {
  server.start = () => Promise.reject(new Error('connection lost'));
  server.snapshot = () => Response.json({ activeRunId: server.proposed });
  await workbench.sendPrompt('hello');
  expect(server.paths.some((path) => path.endsWith('/snapshot'))).toBe(true);
  expect(server.paths).not.toContain('/ag-ui');
  expect(workbench.activeThread.activeRunId).toBe(server.proposed);
  expect(workbench.isRunning).toBe(true);
});

it('recognizes an already journaled run even after its terminal event', async () => {
  enableJournal();
  server.start = async () => {
    const event = { runId: server.proposed, threadId: workbench.activeThreadId };
    publish({ ...event, type: 'RUN_STARTED', seq: 1 });
    publish({ ...event, type: 'RUN_FINISHED', seq: 2 });
    await vi.waitFor(() => expect(workbench.isRunning).toBe(false));
    return new Response('lost acknowledgement', { status: 502 });
  };
  await workbench.sendPrompt('hello');
  expect(workbench.isRunning).toBe(false);
  expect(workbench.items.some((item) => item.kind === 'notice')).toBe(false);
  expect(server.paths).not.toContain('/ag-ui');
});

it('surfaces a 409 resume conflict and restores the approval', async () => {
  server.start = () => Response.json({ detail: 'Already running' }, { status: 409 });
  workbench.activeThread.pendingInterrupts = [{ id: 'approve-1', message: 'Proceed?' }];
  await workbench.resolveInterrupts([{ interrupt_id: 'approve-1', approved: true }]);
  expect(server.paths.filter((path) => path.endsWith('/runs'))).toHaveLength(1);
  expect(server.paths).not.toContain('/ag-ui');
  expect(workbench.activeThread.status).toBe('needs_approval');
  expect(workbench.pendingInterrupts).toEqual([{ id: 'approve-1', message: 'Proceed?' }]);
  expect(workbench.items).toContainEqual(expect.objectContaining({
    kind: 'notice', level: 'error', text: 'Already running',
  }));
});

it('forwards queueMode on prompt dispatch and preserves running state when server queues it', async () => {
  let sentBody: Record<string, unknown> = {};
  server.start = () => {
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
  server.start = () => Response.json({ detail: 'Busy' }, { status: 409 });
  server.snapshot = () => Response.json({ activeRunId: 'other-run-id' });
  await workbench.sendPrompt('collide');
  expect(workbench.activeThread.activeRunId).toBe('other-run-id');
  expect(workbench.isRunning).toBe(true);
  expect(workbench.activeThread.status).toBe('running');
  expect(workbench.items).toContainEqual(expect.objectContaining({
    kind: 'notice', level: 'error', text: 'Busy',
  }));
});

it('dispatches model A2UI actions with slash-prefixed userMessage via a2uiAction and never runs local slash commands', async () => {
  let sentBody: Record<string, unknown> = {};
  server.start = () => {
    sentBody = JSON.parse(String(fetchMock.mock.calls.at(-1)?.[1]?.body));
    return Response.json(
      { threadId: workbench.activeThreadId, runId: server.proposed, status: 'running', queued: false },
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
  expect(server.paths.some((p) => p.includes('/commands') || p.includes('/reload'))).toBe(false);
  expect(server.paths.some((p) => p.endsWith('/runs'))).toBe(true);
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
  server.start = () => new Response(null, { status: 404 });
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
  expect(server.paths.some((p) => p.includes('/reload'))).toBe(false);
});

it('preserves the interrupted transcript when a project worker restarts', async () => {
  enableJournal();
  server.start = () => Response.json({ status: 'running' }, { status: 202 });
  await workbench.sendPrompt('keep this prompt');
  publish({
    type: 'CUSTOM', name: JOURNAL_GAP_EVENT_NAME, value: { restarted: true },
  });
  await vi.waitFor(() => expect(workbench.isRunning).toBe(false));
  expect(workbench.items).toContainEqual(expect.objectContaining({ kind: 'user', text: 'keep this prompt' }));
  expect(workbench.items).toContainEqual(expect.objectContaining({ kind: 'notice', level: 'error' }));
  expect(server.paths.some((path) => path.endsWith('/snapshot'))).toBe(false);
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
