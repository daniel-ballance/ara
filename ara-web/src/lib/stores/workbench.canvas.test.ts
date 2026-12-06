import { CANVAS_COMMIT_EVENT_NAME } from '../protocol';
import { beforeEach, expect, it, vi } from 'vitest';
import { fakeServer } from './testHelpers';
import { WorkbenchStore } from './workbench.svelte';

const harness = fakeServer();
const { server, fetchMock, enableJournal, publish } = harness;
let workbench: WorkbenchStore;
beforeEach(() => { workbench = harness.workbench; });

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
  expect(server.paths.some((p) => p.includes('/threads/events'))).toBe(true);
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

it('marks the first auto-revealed Canvas tile unread on the mobile chat tab', async () => {
  enableJournal();
  await workbench.connect();
  const thread = workbench.activeThread;
  const record = {
    instanceId: 'sf_1', surfaceId: 'tile', ownerKind: 'model', placement: 'canvas',
    contentRev: 1, size: 'normal', stale: false, payload: { kind: 'a2ui' },
    createdAt: '', updatedAt: '',
  };
  publish({
    type: 'CUSTOM', name: CANVAS_COMMIT_EVENT_NAME, threadId: thread.id,
    value: {
      version: 1, threadId: thread.id, canvasRev: 1, op: 'render', actor: 'model',
      revealHint: 'auto', surface: record, layout: { order: ['sf_1'], layoutRev: 1, userArranged: false },
    },
  });
  await vi.waitFor(() => expect(workbench.stageOpen).toBe(true));
  expect(workbench.stageMobileTab).toBe('chat');
  expect(thread.canvasUnreadCount).toBe(1);
  workbench.closeStage();
  expect(thread.canvasUnreadCount).toBe(0);
});

it('applies a delayed page creation to its original thread without opening Canvas on the new one', async () => {
  const origin = workbench.activeThread;
  const other = workbench.ensureThread(workbench.activeProjectId, 'other-thread');
  const page = { id: 'new-page', title: 'Second page', order: [] };
  let finish!: (response: Response) => void;
  fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => { finish = resolve; }));

  const creation = workbench.createCanvasPage(page.title);
  expect(fetchMock.mock.calls[0]?.[0]).toContain('/threads/' + origin.id + '/surfaces/pages');
  workbench.activeThreadId = other.id;
  finish(Response.json({
    page,
    commit: {
      version: 1,
      threadId: origin.id,
      canvasRev: 1,
      op: 'pages',
      actor: 'user',
      revealHint: 'user',
      revealPageId: page.id,
      layout: {
        order: [],
        pages: [{ id: 'main', title: 'Main', order: [] }, page],
        layoutRev: 1,
        userArranged: false,
      },
    },
  }));
  await creation;

  expect(origin.canvasPages).toContainEqual(page);
  expect(origin.resolvedActiveCanvasPageId).toBe('main');
  expect(other.canvasPages).not.toContainEqual(page);
  expect(workbench.activeThread).toBe(other);
  expect(workbench.stageOpen).toBe(false);
});

it('pins cold Canvas commands and surface actions to the thread the user acted on', async () => {
  let resolveChunk!: () => void;
  const chunk = new Promise<void>((resolve) => { resolveChunk = resolve; });
  const cold = new WorkbenchStore({
    canvasRuntimeLoader: { current: null, load: () => chunk.then(() => import('./canvasRuntime')) },
  });
  const origin = cold.activeThread;
  origin.applySurfacesProjection({
    schemaVersion: 1, threadId: origin.id, canvasRev: 1, surfaces: [],
    layout: { order: [], layoutRev: 3, userArranged: false },
  });
  const arranged = cold.arrangeCanvas(['sf_1']);
  const action = cold.triggerSurfaceAction('sf_1', {
    version: '1.0', action: { name: 'go', surfaceId: 'tile', sourceComponentId: 'b', timestamp: '', context: {} },
  });
  const other = cold.ensureThread(cold.activeProjectId, 'thread-b');
  cold.activeThreadId = other.id;
  resolveChunk();
  await Promise.all([arranged, action]);

  const paths = fetchMock.mock.calls.map(([path]) => String(path)).filter((p) => p.includes('/threads/'));
  expect(paths.some((p) => p.includes(`/threads/${origin.id}/surfaces/arrange`))).toBe(true);
  expect(paths.some((p) => p.includes(`/threads/${origin.id}/surface-action`))).toBe(true);
  expect(paths.some((p) => p.includes(`/threads/${other.id}/`))).toBe(false);
  cold.disconnect();
});
