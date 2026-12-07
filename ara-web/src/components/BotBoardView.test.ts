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
      if (url.includes('/modules/groceries/surface-action') && init?.method === 'POST') {
        return new Response(JSON.stringify({ ok: true }), { status: 200 });
      }
      return new Response('{}', { status: 404 });
    });
    vi.stubGlobal('fetch', fetchMock);

    const tiles = await fetchBotBoardSurfaces({ token: null }, '/p/bot-meals', 'thread-1');
    expect(tiles).toHaveLength(1);
    expect(tiles[0]?.surface.surfaceId).toBe('grocery-list');

    await dispatchBotBoardAction({ token: null }, '/p/bot-meals', 'groceries', {
      surfaceId: 'grocery-list',
      instanceId: 'tile-1',
      actionId: 'sync_cart',
      payload: { item: 'cilantro' },
    });
    expect(fetchMock).toHaveBeenCalledWith(
      '/p/bot-meals/modules/groceries/surface-action',
      expect.objectContaining({ method: 'POST' }),
    );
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
