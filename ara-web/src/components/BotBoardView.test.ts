import { render } from 'svelte/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  dispatchBotBoardAction,
  fetchBotBoardSurfaces,
  parseBotBoardUrl,
  projectionToSurfaces,
} from '../lib/api/bots';
import BotBoardView from './BotBoardView.svelte';
import BotsDialog from './BotsDialog.svelte';

const MOCK_PROJECTION = {
  ok: true,
  scopeId: 'groceries',
  surfaces: {
    tiles: [
      {
        id: 'tile-1',
        title: 'Weekly Groceries',
        payload: {
          surface: {
            surfaceId: 'grocery-list',
            catalogId: 'ara:standard',
            dataModel: { heading: 'Store Checklist' },
            components: [
              { id: 'root', component: 'Column', children: ['title', 'syncBtn'] },
              { id: 'title', component: 'Text', text: { path: '/heading' }, variant: 'h2' },
              { id: 'syncBtn', component: 'Button', label: 'Sync Cart', action: { name: 'sync_cart' } },
            ],
          },
        },
      },
    ],
  },
};

describe('Bot Live Board API helpers and components', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('parses Slack Live Board deep-link query params cleanly', () => {
    expect(parseBotBoardUrl('?bot=meals&board=groceries')).toEqual({ botId: 'meals', boardId: 'groceries' });
    expect(parseBotBoardUrl('?bot=family')).toEqual({ botId: 'family', boardId: null });
    expect(parseBotBoardUrl('')).toBeNull();
  });

  it('unwraps nested module surface projections into A2UISurfaceState tiles', () => {
    const tiles = projectionToSurfaces(MOCK_PROJECTION);
    expect(tiles).toHaveLength(1);
    expect(tiles[0]?.title).toBe('Weekly Groceries');
    expect(tiles[0]?.surface.dataModel).toEqual({ heading: 'Store Checklist' });
    expect(Object.keys(tiles[0]?.surface.components ?? {})).toContain('root');
  });

  it('falls back from /modules to /threads when fetching and dispatching board actions', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes('/modules/thread-1/surfaces')) {
        return new Response(JSON.stringify({ ok: true, surfaces: { tiles: [] } }), { status: 200 });
      }
      if (url.includes('/threads/thread-1/surfaces')) {
        return new Response(JSON.stringify(MOCK_PROJECTION), { status: 200 });
      }
      if (url.includes('/threads/thread-1/surface-action') && init?.method === 'POST') {
        return new Response(JSON.stringify({ ok: true }), { status: 200 });
      }
      return new Response('{}', { status: 404 });
    });
    vi.stubGlobal('fetch', fetchMock);

    const { tiles, scope } = await fetchBotBoardSurfaces({ token: null }, '/p/bot-meals', 'thread-1');
    expect(tiles).toHaveLength(1);
    expect(tiles[0]?.surface.surfaceId).toBe('grocery-list');

    await dispatchBotBoardAction({ token: null }, '/p/bot-meals', 'thread-1', scope, {
      surfaceId: 'grocery-list',
      instanceId: 'tile-1',
      actionId: 'sync_cart',
      payload: { item: 'cilantro' },
    });
    expect(fetchMock).toHaveBeenCalledWith(
      '/p/bot-meals/threads/thread-1/surface-action',
      expect.objectContaining({ method: 'POST' }),
    );
  });

  it('preserves the actual instance id from a thread projection', () => {
    const [tile] = projectionToSurfaces({ surfaces: [{
      instanceId: 'sf_2', surfaceId: 'notes', payload: { components: [{ id: 'root', component: 'Text' }] },
    }] });
    expect(tile?.id).toBe('sf_2');
    expect(tile?.surface.surfaceId).toBe('notes');
  });

  it('sends a single POST and never retries a failed write against another scope', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(Response.json({ detail: 'Denied' }, { status: 403 }))
      .mockResolvedValueOnce(Response.json({ ok: false, code: 'stale_confirmation' }));
    vi.stubGlobal('fetch', fetchMock);
    const submit = () => dispatchBotBoardAction({}, '/p/demo', 'notes', 'modules', {
      surfaceId: 'note', instanceId: 'sf_1', actionId: 'delete_note',
    });
    await expect(submit()).rejects.toThrow('Authentication required');
    await expect(submit()).rejects.toThrow('stale_confirmation');
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls.every(([url]) => url === '/p/demo/modules/notes/surface-action')).toBe(true);
  });

  it('redeems the preview token without resending mutable form data', async () => {
    const approval = { confirmationToken: 'one-shot', planDigest: 'sha256:pinned' };
    const confirmation = {
      ...approval, tool: 'delete_note', server: 'notes', args: { id: 'draft' }, destructive: true, trustedTemplate: true,
    };
    const fetchMock = vi.fn().mockResolvedValueOnce(Response.json({
      ok: false, code: 'confirmation_required', confirmation,
    })).mockResolvedValueOnce(Response.json({ ok: true }));
    vi.stubGlobal('fetch', fetchMock);
    const action = { surfaceId: 'note', instanceId: 'sf_1', actionId: 'delete_note', dataModel: { id: 'draft' } };
    const pending = await dispatchBotBoardAction({}, '/p/demo', 'notes', 'modules', action);
    expect(pending).toEqual(confirmation);
    action.dataModel.id = 'other';
    const result = await dispatchBotBoardAction({}, '/p/demo', 'notes', 'modules', action, pending!);
    expect(result).toBeNull();
    expect(JSON.parse(fetchMock.mock.calls[1]![1].body)).toEqual({
      surfaceId: 'note', instanceId: 'sf_1', actionId: 'delete_note',
      confirmed: true, startRun: false, ...approval,
    });
  });

  it('renders BotBoardView and BotsDialog semantic markup cleanly', () => {
    const board = render(BotBoardView, {
      props: {
        botId: 'meals',
        boardId: 'groceries',
        authToken: null,
        onClose: () => {},
        onOpenBotsManager: () => {},
        onSwitchBot: () => {},
      },
    });
    expect(board.body).toContain('aria-label="Bot Live Board"');
    expect(board.body).toContain('groceries');

    const dialog = render(BotsDialog, {
      props: {
        open: false,
        authToken: null,
        onClose: () => {},
        onOpenBoard: () => {},
      },
    });
    expect(dialog.body).toContain('aria-labelledby="bots-dialog-title"');
    expect(dialog.body).toContain('role="tablist"');
    expect(dialog.body).toContain('Slack Bridges');
  });
});
