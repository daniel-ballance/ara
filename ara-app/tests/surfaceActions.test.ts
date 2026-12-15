import { afterEach, expect, it, vi } from 'vitest';
import type { A2UIActionMessage } from '@ara/ui/a2ui';
import type { AraRequestInput, AraRequestResult } from '../src/shared/ipc';
import { AraAppStore } from '../src/renderer/src/lib/appStore.svelte';
import { createMockAraBridge } from './testBridge';

const challenge = (expiresAt?: string) => ({
  ok: false, code: 'confirmation_required', instanceId: 'sf1',
  confirmation: {
    tool: 'delete_note', server: 'notes', destructive: true, trustedTemplate: true, args: { id: 'draft' },
    confirmationToken: 'single-use', planDigest: 'sha256:pinned', expiresAt,
  },
});
const reply = (data: unknown) => ({ ok: true, status: 200, data });

function setup(...responses: Array<AraRequestResult | Promise<AraRequestResult>>) {
  const posts: AraRequestInput[] = [];
  const request = vi.fn(async (req: AraRequestInput): Promise<AraRequestResult<unknown>> => {
    if (req.method !== 'POST') return reply({});
    posts.push(structuredClone(req));
    return (await responses.shift()) ?? reply({});
  });
  const store = new AraAppStore(createMockAraBridge({ request }), 'win-a');
  store.workspace = { kind: 'module', moduleId: 'notes' };
  store.tiles = [{
    instanceId: 'sf1', surfaceId: 'note', kind: 'a2ui', title: 'Note', role: 'detail', size: 'normal',
    live: true, exportable: false, replayable: false, toolSummary: [],
    surface: { surfaceId: 'note', catalogId: 'test', components: {}, sendDataModel: true, deleted: false, dataModel: { id: 'draft' } },
  }];
  const msg: A2UIActionMessage = {
    version: '1.0', action: { name: 'delete', sourceComponentId: 'btn', surfaceId: 'note', timestamp: '', context: { id: 'draft' } },
  };
  return { store, msg, request, posts, submit: () => store.dispatchSurfaceAction(store.tiles[0], msg) };
}

afterEach(() => vi.useRealTimers());

it('confirms only the displayed identity, window, token and digest once, even if the form changes', async () => {
  const preview = challenge();
  const { store, posts, msg, submit } = setup(reply(preview), reply({ ok: true, message: 'Deleted' }));
  await submit();
  expect(Object.isFrozen(store.pendingConfirmation?.confirmation)).toBe(true);
  store.updateTileDataModel('sf1', { id: 'other' });
  msg.action.name = 'different';
  msg.action.context.id = 'edited';
  preview.confirmation.confirmationToken = 'replacement';
  await submit();
  await Promise.all([store.confirmPendingAction(), store.confirmPendingAction()]);
  expect(posts).toHaveLength(2);
  expect(posts[0].body).toMatchObject({ payload: { id: 'draft' }, dataModel: { id: 'draft' } });
  expect(posts[1]).toEqual({
    method: 'POST', path: '/modules/notes/surface-action',
    body: {
      instanceId: 'sf1', surfaceId: 'note', actionId: 'delete', sourceComponentId: 'btn', viewId: 'win-a',
      confirmed: true, confirmationToken: 'single-use', planDigest: 'sha256:pinned',
    },
  });
  expect(store.pendingConfirmation).toBeNull();
  expect(store.notice).toEqual({ tone: 'ok', text: 'Deleted' });
});

it('discards expired confirmations without another POST', async () => {
  vi.useFakeTimers();
  const { store, posts, submit } = setup(reply(challenge(new Date(Date.now() + 500).toISOString())));
  await submit();
  expect(store.pendingConfirmation).not.toBeNull();
  vi.advanceTimersByTime(501);
  expect(store.pendingConfirmation).toBeNull();
  await store.confirmPendingAction();
  expect(posts).toHaveLength(1);
  expect(store.notice?.tone).toBe('warn');
});

it.each(['route', 'view', 'removed', 'cancel'] as const)('does not redeem after a change of %s', async (change) => {
  const { store, posts, submit } = setup(reply(challenge()));
  await submit();
  if (change === 'route') store.workspace = { kind: 'chat', threadId: 'notes' };
  if (change === 'view') store.viewId = 'win-b';
  if (change === 'removed') store.tiles = [];
  if (change === 'cancel') store.cancelPendingAction();
  await store.confirmPendingAction();
  expect(posts).toHaveLength(1);
  expect(store.pendingConfirmation).toBeNull();
});

it('ignores a late challenge after navigation', async () => {
  const deferred = Promise.withResolvers<AraRequestResult>();
  const { store, submit } = setup(deferred.promise);
  const sent = submit();
  store.openNewChat();
  deferred.resolve(reply(challenge()));
  await sent;
  expect(store.pendingConfirmation).toBeNull();
  expect(store.actionBusy).toBe(false);
});

it.each([null, {}, { ok: 'true' }, { ok: false }, { ...challenge(), instanceId: 'other' },
  { ...challenge(), confirmation: { ...challenge().confirmation, confirmationToken: ' ' } },
  challenge('not-a-date')])('rejects malformed action replies without refresh or approval (%#)', async (data) => {
  const { store, request, submit } = setup(reply(data));
  await submit();
  expect(store.pendingConfirmation).toBeNull();
  expect(store.notice?.tone).toBe('err');
  expect(request).toHaveBeenCalledOnce();
});

it('never treats a transport failure as a valid challenge', async () => {
  const { store, submit } = setup({ ok: false, status: 403, data: challenge(), error: 'Denied' });
  await submit();
  expect(store.pendingConfirmation).toBeNull();
  expect(store.notice).toEqual({ tone: 'warn', text: 'Denied' });
});

it('does not open a replacement challenge on redemption', async () => {
  const { store, submit, posts } = setup(reply(challenge()), reply(challenge()));
  await submit();
  await store.confirmPendingAction();
  expect(store.pendingConfirmation).toBeNull();
  expect(store.notice?.tone).toBe('err');
  expect(posts).toHaveLength(2);
});
