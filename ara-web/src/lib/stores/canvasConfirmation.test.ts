import { afterEach, expect, it, vi } from 'vitest';
import type { A2UIActionMessage } from '../a2ui';
import type { SurfaceRecord, ToolConfirmationPayload } from '../types';
import { createFakeBrowserEnv, fakeServer } from './testHelpers';
import { workbenchInternals } from './workbenchInternals';

const harness = fakeServer();
const { fetchMock } = harness;

afterEach(() => {
  vi.useRealTimers();
});

const record = (dataModel: Record<string, unknown>, placement: SurfaceRecord['placement'] = 'canvas'): SurfaceRecord => ({
  instanceId: 'sf_1', surfaceId: 'tile', ownerKind: 'model', placement, contentRev: 1, size: 'normal',
  payload: { kind: 'a2ui', components: [{ id: 'root', component: 'Column', children: [] }], dataModel },
  stale: false, createdAt: '', updatedAt: '',
});

const actionMsg = (name = 'delete'): A2UIActionMessage => ({
  version: '1.0',
  action: { name, surfaceId: 'tile', sourceComponentId: 'btn', timestamp: '2026-12-06T00:00:00Z', context: {} },
});

const challenge = (token: string, extra: Partial<ToolConfirmationPayload> = {}): ToolConfirmationPayload => ({
  tool: 'delete_note', server: 'notes', args: { id: 'n1' }, destructive: true, trustedTemplate: true,
  confirmationToken: token, ...extra,
});

function seedTile(dataModel: Record<string, unknown> = { amount: 1 }) {
  const workbench = harness.workbench;
  const thread = workbench.activeThread;
  thread.applySurfacesProjection({
    schemaVersion: 1, threadId: thread.id, canvasRev: 1, surfaces: [record(dataModel)],
    layout: { order: ['sf_1'], layoutRev: 1, userArranged: false },
  });
  return { workbench, thread };
}

type Route = (path: string, body: Record<string, unknown> | null) => Response | Promise<Response> | undefined;

function routeFetch(route: Route) {
  fetchMock.mockImplementation(async (input, init) => {
    const path = String(input);
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : null;
    return (await route(path, body)) ?? Response.json({ sessions: [] });
  });
}

const bodiesFor = (suffix: string) => fetchMock.mock.calls
  .filter(([path]) => String(path).endsWith(suffix))
  .map(([, init]) => JSON.parse(String(init?.body)) as Record<string, unknown>);

const required = (token: string, extra?: Partial<ToolConfirmationPayload>) => Response.json({
  ok: false, code: 'confirmation_required', mode: 'mcp_tool', instanceId: 'sf_1', confirmation: challenge(token, extra),
});

it('submits only the displayed confirmationToken and never re-reads mutated form state', async () => {
  const { workbench } = seedTile({ amount: 1 });
  const responses = [required('tok-1'), Response.json({ ok: true, mode: 'mcp_tool', instanceId: 'sf_1' })];
  routeFetch((path) => (path.endsWith('/surface-action') ? responses.shift() : undefined));

  const clicked = actionMsg();
  clicked.action.context = { id: 'n1', amount: 1 }; // resolved event context at click time
  await workbench.triggerSurfaceAction('sf_1', clicked);
  const pending = workbench.pendingToolConfirmation;
  expect(pending?.confirmation.confirmationToken).toBe('tok-1');
  expect(pending).toMatchObject({ instanceId: 'sf_1', surfaceId: 'tile', actionId: 'delete', sourceComponentId: 'btn' });
  expect(Object.isFrozen(pending?.confirmation)).toBe(true);

  // The user keeps editing behind the dialog; confirmation must not pick this up.
  workbench.updateManagedSurfaceDataModel('sf_1', { amount: 999 });
  await workbench.confirmPendingToolAction();

  const [first, confirmed] = bodiesFor('/surface-action');
  expect(first).toMatchObject({ dataModel: { amount: 1 } });
  expect(first).not.toHaveProperty('confirmationToken');
  expect(first).toMatchObject({ action: { context: { id: 'n1', amount: 1 } } });
  // Redeem the pinned challenge: identity + token only, empty context/payload, no data model.
  expect(confirmed).toMatchObject({
    confirmed: true, confirmationToken: 'tok-1', instanceId: 'sf_1', surfaceId: 'tile',
    action: { ...actionMsg().action, context: {} }, payload: {},
  });
  expect(confirmed.action).toEqual({ ...actionMsg().action, context: {} });
  expect(confirmed).not.toHaveProperty('dataModel');
  expect(workbench.pendingToolConfirmation).toBeNull();
});

it('forwards planDigest alongside confirmationToken on dry-run preview confirmations', async () => {
  const { workbench } = seedTile({ selected: [1, 2, 3, 4, 5, 6] });
  const responses = [
    required('tok-plan', {
      planDigest: 'sha256:plan123',
      preview: { summary: '6 devices', will_pause: true },
    }),
    Response.json({ ok: true, mode: 'mcp_tool', instanceId: 'sf_1' }),
  ];
  routeFetch((path) => (path.endsWith('/surface-action') ? responses.shift() : undefined));

  await workbench.triggerSurfaceAction('sf_1', actionMsg('schedule'));
  expect(workbench.pendingToolConfirmation?.confirmation.planDigest).toBe('sha256:plan123');
  await workbench.confirmPendingToolAction();

  const [, confirmed] = bodiesFor('/surface-action');
  expect(confirmed).toMatchObject({
    confirmed: true,
    confirmationToken: 'tok-plan',
    planDigest: 'sha256:plan123',
  });
});

it('ignores stale out-of-order challenges and never reopens a dismissed dialog', async () => {
  const { workbench } = seedTile();
  const deferred: Array<(r: Response) => void> = [];
  routeFetch((path) => (path.endsWith('/surface-action')
    ? new Promise<Response>((resolve) => { deferred.push(resolve); })
    : undefined));

  const slow = workbench.triggerSurfaceAction('sf_1', actionMsg('first'));
  const fast = workbench.triggerSurfaceAction('sf_1', actionMsg('second'));
  await vi.waitFor(() => expect(deferred).toHaveLength(2));
  deferred[1](required('tok-new'));
  await fast;
  expect(workbench.pendingToolConfirmation?.confirmation.confirmationToken).toBe('tok-new');
  deferred[0](required('tok-old'));
  await slow;
  expect(workbench.pendingToolConfirmation?.confirmation.confirmationToken).toBe('tok-new');

  // Dismissed: a late response from a request started before the dismissal stays closed.
  const late = workbench.triggerSurfaceAction('sf_1', actionMsg('third'));
  await vi.waitFor(() => expect(deferred).toHaveLength(3));
  workbench.cancelPendingToolAction();
  deferred[2](required('tok-late'));
  await late;
  expect(workbench.pendingToolConfirmation).toBeNull();
});

it('clears the pending challenge on thread switch, tile dismissal, disconnect and expiry', async () => {
  const { workbench, thread } = seedTile();
  routeFetch((path) => {
    if (path.endsWith('/surface-action')) return required('tok');
    if (path.endsWith('/surfaces/sf_1')) {
      return Response.json({
        ok: true, undoToken: null,
        commit: {
          version: 1, threadId: thread.id, canvasRev: 2, op: 'remove', actor: 'user', revealHint: 'none',
          surface: record({}, 'removed'), layout: { order: [], layoutRev: 2, userArranged: false },
        },
      });
    }
    return undefined;
  });

  await workbench.triggerSurfaceAction('sf_1', actionMsg());
  expect(workbench.pendingToolConfirmation).not.toBeNull();
  await workbench.selectThread(workbench.activeProjectId, 'other-thread');
  expect(workbench.pendingToolConfirmation).toBeNull();

  await workbench.selectThread(thread.projectId, thread.id);
  await workbench.triggerSurfaceAction('sf_1', actionMsg());
  expect(workbench.pendingToolConfirmation).not.toBeNull();
  await workbench.dismissSurface('sf_1');
  expect(workbench.pendingToolConfirmation).toBeNull();

  // Restore the tile (newer projection) to check disconnect.
  thread.applySurfacesProjection({
    schemaVersion: 1, threadId: thread.id, canvasRev: 3, surfaces: [record({})],
    layout: { order: ['sf_1'], layoutRev: 3, userArranged: false },
  });
  await workbench.triggerSurfaceAction('sf_1', actionMsg());
  expect(workbench.pendingToolConfirmation).not.toBeNull();
  workbench.disconnect();
  expect(workbench.pendingToolConfirmation).toBeNull();
});

it('drops expired challenges with a warning instead of submitting a dead token', async () => {
  vi.useFakeTimers();
  const { workbench } = seedTile();
  const toast = vi.spyOn(workbench, 'showToast');
  const responses = [
    required('tok-past', { expiresAt: new Date(Date.now() - 1_000).toISOString() }),
    required('tok-soon', { expiresAt: new Date(Date.now() + 5_000).toISOString() }),
  ];
  routeFetch((path) => (path.endsWith('/surface-action') ? responses.shift() : undefined));

  await workbench.triggerSurfaceAction('sf_1', actionMsg());
  expect(workbench.pendingToolConfirmation).toBeNull();
  await workbench.triggerSurfaceAction('sf_1', actionMsg());
  expect(workbench.pendingToolConfirmation?.confirmation.confirmationToken).toBe('tok-soon');
  await vi.advanceTimersByTimeAsync(5_001);
  expect(workbench.pendingToolConfirmation).toBeNull();
  expect(toast.mock.calls.filter(([, tone]) => tone === 'warning')).toHaveLength(2);
});

it("clears the running indicator on phase 'cancelled' and keys activity per thread", async () => {
  vi.useFakeTimers();
  createFakeBrowserEnv();
  const { workbench, thread } = seedTile();
  const stage = workbench[workbenchInternals].stage;
  const act = {
    callId: 'c1', threadId: thread.id, instanceId: 'sf_1', surfaceId: 'tile', pageId: 'main',
    actionId: 'go', actor: 'model' as const, tool: 'search', phase: 'running' as const,
  };
  stage.handleCanvasActivity(thread.projectId, thread.id, act);
  // A forked thread reusing the same instanceId never leaks into the foreground thread.
  stage.handleCanvasActivity(thread.projectId, 'fork', { ...act, threadId: 'fork', callId: 'c9' });
  expect(workbench.canvasActivityByInstance.sf_1?.phase).toBe('running');
  expect(workbench.canvasActivityByInstance.sf_1?.callId).toBe('c1');

  stage.handleCanvasActivity(thread.projectId, thread.id, { ...act, phase: 'cancelled' });
  expect(workbench.canvasActivityByInstance.sf_1?.phase).toBe('cancelled');
  await vi.advanceTimersByTimeAsync(3_000);
  expect(workbench.canvasActivityByInstance.sf_1).toBeUndefined();
});

it('tracks ara.canvas.presence peers without echoing this tab and reports leaving', async () => {
  createFakeBrowserEnv();
  const { workbench, thread } = seedTile();
  const stage = workbench[workbenchInternals].stage;
  routeFetch(() => Response.json({ ok: true }));
  const own = stage.presence.clientId;
  stage.handleCanvasPresence(thread.projectId, thread.id, {
    threadId: thread.id,
    peers: [
      { clientId: own, clientKind: 'web', updatedAt: '' },
      { clientId: 'tui-1', clientKind: 'tui', activePageId: 'main', updatedAt: '' },
    ],
  });
  expect(stage.presence.peersFor(thread.projectId, thread.id).map((p) => p.clientId)).toEqual(['tui-1']);
  expect(stage.presence.peersFor(thread.projectId, 'fork')).toEqual([]);

  workbench.connected = true;
  workbench.openStage();
  workbench.closeStage();
  await vi.waitFor(() => expect(bodiesFor('/canvas/presence')).toHaveLength(2));
  const [opened, closed] = bodiesFor('/canvas/presence');
  expect(opened).toMatchObject({ clientId: own, clientKind: 'web', leaving: false, activePageId: 'main' });
  expect(closed).toMatchObject({ clientId: own, clientKind: 'web', leaving: true, focusedInstanceId: null });
});

it('auto-applies defaultCanvas only if pristine and keeps the compact copilot closed', async () => {
  const { workbench, thread } = seedTile();
  thread.applySurfacesProjection({
    schemaVersion: 1, threadId: thread.id, canvasRev: 2, surfaces: [],
    layout: { order: [], layoutRev: 2, userArranged: false },
  });
  routeFetch((path) => (path.endsWith('/apply-template')
    ? Response.json({ ok: true, skipped: true, reason: 'not_pristine' })
    : undefined));
  const toast = vi.spyOn(workbench, 'showToast');
  workbench.connected = true;
  workbench.defaultCanvasTemplate = 'dash';
  workbench.toggleWebLayout({ compactViewport: true });
  expect(workbench.webLayout).toBe('canvas-first');
  expect(workbench.copilotOpen).toBe(false);
  await vi.waitFor(() => expect(bodiesFor('/apply-template')).toHaveLength(1));
  expect(bodiesFor('/apply-template')[0]).toMatchObject({ name: 'dash', onlyIfPristine: true });
  // A server-side "not pristine" refusal is silent (no bogus "Opened template" toast).
  await Promise.resolve();
  expect(toast).not.toHaveBeenCalled();
});

it('requires explicit success and refuses a replacement challenge after approval', async () => {
  const { workbench } = seedTile();
  const toast = vi.spyOn(workbench, 'showToast');
  const responses = [
    Response.json({ message: 'Unverified' }),
    required(' '),
    required('one'),
    required('two'),
  ];
  routeFetch((path) => (path.endsWith('/surface-action') ? responses.shift() : undefined));
  await workbench.triggerSurfaceAction('sf_1', actionMsg());
  await workbench.triggerSurfaceAction('sf_1', actionMsg());
  expect(workbench.pendingToolConfirmation).toBeNull();
  await workbench.triggerSurfaceAction('sf_1', actionMsg());
  expect(workbench.pendingToolConfirmation?.confirmation.confirmationToken).toBe('one');
  await workbench.confirmPendingToolAction();
  expect(workbench.pendingToolConfirmation).toBeNull();
  expect(toast.mock.calls.filter(([, tone]) => tone === 'error')).toHaveLength(3);
  expect(bodiesFor('/surface-action')).toHaveLength(4);
});
