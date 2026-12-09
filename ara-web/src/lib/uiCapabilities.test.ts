import { beforeEach, describe, expect, it, vi } from 'vitest';
import { CustomizationManager, type AraWebAPI } from './customizations.svelte';
import { UnauthorizedError } from './agui';
import {
  buildWebCapabilities,
  resetSyncedWebCapabilities,
  syncWebCapabilities,
} from './uiCapabilities';

describe('ara-web UI capability discovery', () => {
  beforeEach(() => {
    resetSyncedWebCapabilities();
    vi.restoreAllMocks();
  });

  it('builds web manifest matching A2UINode components plus custom registered specs', async () => {
    const onComponentsChanged = vi.fn();
    let disposeTicker: (() => void) | undefined;
    const mgr = new CustomizationManager({
      runCommand: async () => {},
      sendPrompt: async () => {},
      toast: () => {},
      onComponentsChanged,
      loadModule: async () => ({
        activate(api: AraWebAPI) {
          disposeTicker = api.registerComponent(
            'StockTicker',
            (el: HTMLElement) => {
              el.textContent = 'NVDA';
            },
            {
              description: 'Live ticker pill',
              category: 'data',
              props: { symbol: { type: 'string' }, price: { type: 'number' } },
              required: ['symbol', 'price'],
              keywords: ['stock', 'ticker'],
            },
          );
          api.registerComponent('LegacyBadge', (el: HTMLElement) => {
            el.textContent = 'badge';
          });
        },
      }),
    });

    const fetchMock = vi.fn<typeof fetch>(async (input) => {
      const url = String(input);
      if (url.endsWith('/customizations')) {
        return Response.json({
          revision: 'rev-1',
          themes: [],
          styles: [],
          scripts: [{ name: 'ticker.js', url: '/ext/a1' }],
          untrusted: [],
        });
      }
      return new Response('export function activate() {}', { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);

    await mgr.loadForProject('default', { baseUrl: '', token: null });
    // Bulk script activation suppresses per-script notifications; loadActiveCustomizations syncs once.
    expect(onComponentsChanged).not.toHaveBeenCalled();

    const caps = buildWebCapabilities('web-tab-1', mgr);
    expect(caps.clientKind).toBe('web');
    expect(caps.components).toContain('Icon');
    expect(caps.components).toContain('DataGrid');
    expect(caps.components).toContain('ActionForm');
    expect(caps.components).not.toContain('LogStream');
    expect(caps.components).toContain('StockTicker');
    expect(caps.components).toContain('LegacyBadge');
    expect(caps.componentSpecs).toEqual([
      expect.objectContaining({
        name: 'StockTicker',
        description: 'Live ticker pill',
        required: ['symbol', 'price'],
      }),
    ]);

    // Disposing a component after activation notifies listeners and removes it from the manifest.
    disposeTicker?.();
    expect(onComponentsChanged).toHaveBeenCalledTimes(1);
    const after = buildWebCapabilities('web-tab-1', mgr);
    expect(after.components).not.toContain('StockTicker');
    expect(after.componentSpecs).toBeUndefined();
    expect(after.catalogHash).not.toBe(caps.catalogHash);
  });

  it('deduplicates unchanged catalogHash PUTs and handles 404/401 cleanly', async () => {
    const mgr = new CustomizationManager({
      runCommand: async () => {},
      sendPrompt: async () => {},
      toast: () => {},
    });
    const fetchMock = vi.fn<typeof fetch>(async () => Response.json({ ok: true }));
    vi.stubGlobal('fetch', fetchMock);

    await syncWebCapabilities({ baseUrl: '/p/a', token: 'tok' }, 'web-1', mgr);
    await syncWebCapabilities({ baseUrl: '/p/a', token: 'tok' }, 'web-1', mgr);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/p/a/ui/capabilities');
    expect(init?.method).toBe('PUT');

    // force=true re-uploads even when hash is unchanged.
    await syncWebCapabilities({ baseUrl: '/p/a', token: 'tok' }, 'web-1', mgr, { force: true });
    expect(fetchMock).toHaveBeenCalledTimes(2);

    // 404 on older servers does not throw.
    fetchMock.mockResolvedValueOnce(new Response('not found', { status: 404 }));
    await expect(
      syncWebCapabilities({ baseUrl: '/p/old', token: null }, 'web-1', mgr),
    ).resolves.toBeUndefined();

    // 401 propagates UnauthorizedError.
    fetchMock.mockResolvedValueOnce(new Response('unauthorized', { status: 401 }));
    await expect(
      syncWebCapabilities({ baseUrl: '/p/auth', token: null }, 'web-1', mgr),
    ).rejects.toBeInstanceOf(UnauthorizedError);
  });
});
