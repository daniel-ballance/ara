import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { SurfaceRecord } from '../types';
import { PRESENCE_HEARTBEAT_MS } from './canvasPresence.svelte';
import { classifyDraftSyncError } from './canvasDraftSync';
import { HttpStatusError, UnauthorizedError } from '../agui';
import { createFakeBrowserEnv, fakeServer } from './testHelpers';
import type { WorkbenchStore } from './workbench.svelte';

const harness = fakeServer();
const { fetchMock } = harness;
let workbench: WorkbenchStore;

type Route = (path: string, init: RequestInit | undefined) => Response | Promise<Response> | undefined;

function route(handler: Route) {
  const fallback = fetchMock.getMockImplementation();
  fetchMock.mockImplementation(async (input, init) =>
    (await handler(String(input), init)) ?? (fallback ? fallback(input, init) : Response.json({})));
}

const callsTo = (suffix: string, method?: string) => fetchMock.mock.calls.filter(([path, init]) =>
  String(path).includes(suffix) && (!method || (init?.method ?? 'GET') === method));
const presenceBodies = () => callsTo('/canvas/presence', 'POST')
  .map(([, init]) => JSON.parse(String(init?.body)) as { leaving: boolean });
const surfacesGets = (threadId: string) => fetchMock.mock.calls
  .filter(([path, init]) => String(path).endsWith(`/threads/${threadId}/surfaces`) && !init?.method);

const record = (dataModel: Record<string, unknown>): SurfaceRecord => ({
  instanceId: 'sf_1', surfaceId: 'tile', ownerKind: 'model', placement: 'canvas', contentRev: 1, size: 'normal',
  payload: { kind: 'a2ui', components: [{ id: 'root', component: 'Column', children: [] }], dataModel },
  stale: false, createdAt: '', updatedAt: '',
});

function seedTile(dataModel: Record<string, unknown>) {
  const thread = workbench.activeThread;
  thread.applySurfacesProjection({
    schemaVersion: 1, threadId: thread.id, canvasRev: 1, surfaces: [record(dataModel)],
    layout: { order: ['sf_1'], layoutRev: 1, userArranged: false },
  });
  return thread;
}

const modelOf = (rec: SurfaceRecord | undefined) => (rec?.payload.kind === 'a2ui' ? rec.payload.dataModel : undefined);

beforeEach(() => {
  workbench = harness.workbench;
});

afterEach(() => {
  vi.useRealTimers();
});

it('classifies draft sync failures: transient retry, auth hold, permanent 4xx drop', () => {
  expect(classifyDraftSyncError(new TypeError('Failed to fetch'))).toBe('retry');
  expect(classifyDraftSyncError(new HttpStatusError(503, 'busy'))).toBe('retry');
  expect(classifyDraftSyncError(new HttpStatusError(429, 'slow down'))).toBe('retry');
  expect(classifyDraftSyncError(new UnauthorizedError())).toBe('hold');
  for (const status of [400, 404, 409, 413]) expect(classifyDraftSyncError(new HttpStatusError(status, 'no'))).toBe('drop');
});

it('re-sends a draft batch after a transient 5xx instead of dropping it', async () => {
  vi.useFakeTimers();
  workbench.connected = true;
  const thread = seedTile({ title: 'a' });
  let failures = 1;
  route((path, init) => {
    if (init?.method !== 'PATCH') return undefined;
    return failures-- > 0 ? new Response('busy', { status: 503 }) : Response.json({ ok: true, instanceId: 'sf_1', contentRev: 2 });
  });
  workbench.updateManagedSurfaceDataModel('sf_1', { title: 'b' });
  await vi.advanceTimersByTimeAsync(400);
  expect(thread.canvasDraftDirty.sf_1).toEqual({ '/title': null }); // re-queued, still ours
  await vi.advanceTimersByTimeAsync(1500);
  const patches = callsTo('/surfaces/sf_1/data', 'PATCH');
  expect(patches).toHaveLength(2);
  expect(JSON.parse(String(patches[1][1]?.body))).toMatchObject({ patch: { '/title': 'b' } });
  expect(thread.canvasDraftDirty.sf_1).toBeUndefined();
});

it('rolls back a permanently rejected (400) batch, clears dirty pointers, and resyncs the tile', async () => {
  vi.useFakeTimers();
  workbench.connected = true;
  const thread = seedTile({ title: 'server' });
  route((path, init) => {
    if (init?.method === 'PATCH') return new Response('payload too large', { status: 400 });
    if (path.endsWith(`/threads/${thread.id}/surfaces`)) {
      return Response.json({ schemaVersion: 1, threadId: thread.id, canvasRev: 2, surfaces: [record({ title: 'fresh' })] });
    }
    return undefined;
  });
  workbench.updateManagedSurfaceDataModel('sf_1', { title: 'x'.repeat(10) });
  await vi.advanceTimersByTimeAsync(400);
  await vi.waitFor(() => expect(modelOf(thread.surfacesById.sf_1)).toEqual({ title: 'fresh' }));
  expect(thread.canvasDraftDirty).toEqual({});
  expect(surfacesGets(thread.id)).toHaveLength(1);
  expect(workbench.toast?.tone).toBe('warning');
  await vi.advanceTimersByTimeAsync(60_000);
  expect(callsTo('/surfaces/sf_1/data', 'PATCH')).toHaveLength(1);
});

it('reports the visible page after restoring a template without a main page', () => {
  workbench.connected = true;
  const thread = seedTile({});
  thread.canvasLayout.pages = [{ id: 'notes', title: 'Notes', order: ['sf_1'] }];
  thread.activeCanvasPageId = 'main';
  workbench.openStage();
  expect(presenceBodies()[0]).toMatchObject({ activePageId: 'notes', leaving: false });
  workbench.closeStage();
});

it('renews Canvas presence every 15s while open and stops on close', async () => {
  vi.useFakeTimers();
  workbench.connected = true;
  workbench.openStage();
  expect(presenceBodies()).toEqual([expect.objectContaining({ leaving: false })]);
  await vi.advanceTimersByTimeAsync(PRESENCE_HEARTBEAT_MS * 2);
  expect(presenceBodies()).toHaveLength(3);
  workbench.closeStage();
  expect(presenceBodies().at(-1)).toMatchObject({ leaving: true });
  await vi.advanceTimersByTimeAsync(PRESENCE_HEARTBEAT_MS * 4);
  expect(presenceBodies()).toHaveLength(4);
});

it('leaves the old thread and immediately joins the new one on thread switch while Canvas is open', async () => {
  vi.useFakeTimers();
  workbench.connected = true;
  const previous = workbench.activeThread;
  const next = workbench.ensureThread(workbench.activeProjectId, 'next-thread');
  next.applySurfacesProjection({
    schemaVersion: 1, threadId: next.id, canvasRev: 1, surfaces: [record({})],
    layout: { order: ['sf_1'], layoutRev: 1, userArranged: false },
  });
  next.hydrated = true;
  workbench.openStage();
  fetchMock.mockClear();
  await workbench.selectThread(workbench.activeProjectId, 'next-thread');
  const posts = callsTo('/canvas/presence', 'POST').map(([path, init]) => [
    String(path).includes(`/threads/${previous.id}/`) ? 'old' : String(path).includes('/threads/next-thread/') ? 'new' : '?',
    JSON.parse(String(init?.body)).leaving,
  ]);
  expect(posts.slice(0, 2)).toEqual([['old', true], ['new', false]]);
  await vi.advanceTimersByTimeAsync(PRESENCE_HEARTBEAT_MS);
  const renewals = callsTo('/threads/next-thread/canvas/presence', 'POST').length;
  expect(renewals).toBeGreaterThanOrEqual(2);
  expect(callsTo(`/threads/${previous.id}/canvas/presence`, 'POST')).toHaveLength(1);

  // Switching to a thread without tiles closes Canvas, so presence there is left again.
  await workbench.selectThread(workbench.activeProjectId, 'empty-thread');
  expect(workbench.stageOpen).toBe(false);
  expect(presenceBodies().at(-1)).toMatchObject({ leaving: true });
  const settled = presenceBodies().length;
  await vi.advanceTimersByTimeAsync(PRESENCE_HEARTBEAT_MS * 3);
  expect(presenceBodies()).toHaveLength(settled);
});

it('leaves presence when the page is hidden and re-announces it when visible again', async () => {
  const env = createFakeBrowserEnv();
  harness.enableJournal();
  await workbench.connect();
  workbench.openStage();
  env.setVisibility('hidden');
  expect(presenceBodies().at(-1)).toMatchObject({ leaving: true });
  const hiddenCount = presenceBodies().length;
  env.setVisibility('visible');
  await vi.waitFor(() => expect(presenceBodies().length).toBeGreaterThan(hiddenCount));
  expect(presenceBodies().at(-1)).toMatchObject({ leaving: false });
});

it('hydrates existing server tiles when the default template is skipped as not pristine', async () => {
  workbench.connected = true;
  const thread = workbench.activeThread;
  route((path) => {
    if (path.endsWith('/surfaces/apply-template')) {
      return Response.json({ ok: true, skipped: true, reason: 'not_pristine', templateName: 'dash', tileCount: 0 });
    }
    if (path.endsWith(`/threads/${thread.id}/surfaces`)) {
      return Response.json({
        schemaVersion: 1, threadId: thread.id, canvasRev: 3, surfaces: [record({ v: 1 })],
        layout: { order: ['sf_1'], layoutRev: 1, userArranged: false },
      });
    }
    return undefined;
  });
  await workbench.applyCanvasTemplate('dash', { onlyIfPristine: true });
  await vi.waitFor(() => expect(thread.canvasTiles.map((t) => t.instanceId)).toEqual(['sf_1']));
});

it('hydrates Canvas tiles of the server default thread on initial connect without a #thread hash', async () => {
  harness.enableJournal();
  await workbench.connect();
  await vi.waitFor(() => expect(surfacesGets(workbench.activeThreadId)).toHaveLength(1));
});
