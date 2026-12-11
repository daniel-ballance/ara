import { ARA_CATALOG_ID, BASIC_CATALOG_ID } from '@ara/ui/protocol';
import { buildClientCapabilities } from '@ara/ui/catalog';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { activate as registerTicker } from '../../../examples/stock-ticker.mjs';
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
          disposeTicker = registerTicker(api);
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
    expect(caps.a2uiRendererCapabilities['1.0'].supportedCatalogIds).toEqual([BASIC_CATALOG_ID, ARA_CATALOG_ID]);
    expect(caps.functions).toContain('@index');
    expect(caps.components).toContain('Icon');
    expect(caps.components).toContain('DataGrid');
    expect(caps.components).toContain('ActionForm');
    expect(caps.components).not.toContain('LogStream');
    expect(caps.components).toContain('StockTicker');
    expect(caps.components).toContain('LegacyBadge');
    const catalog = caps.a2uiRendererCapabilities['1.0'].inlineCatalogs![0];
    expect(catalog.components.Chart.description).toContain('donut');
    expect(catalog.components.Chart.properties).toMatchObject({
      chartType: { enum: expect.arrayContaining(['donut']) },
    });
    expect(caps.componentSpecs?.find((s) => s.name === 'Text')?.description).toBeTruthy();
    expect(caps.componentSpecs).toContainEqual(
      expect.objectContaining({
        name: 'StockTicker',
        example: expect.objectContaining({ component: 'StockTicker', symbol: 'NVDA', price: 142.5 }),
        required: ['symbol', 'price'],
      }),
    );

    const render = mgr.getRenderer('StockTicker')!;
    const el = { textContent: '' } as HTMLElement;
    const example = caps.componentSpecs!.find((s) => s.name === 'StockTicker')!.example!;
    const component = { id: 'tick', component: 'StockTicker' };
    const context = { surfaceId: 'quote', disabled: false, resolvedProps: example, onAction: vi.fn() };
    const handle = render(el, component, context);
    expect(el.textContent).toBe('NVDA  $142.50 (+1.2%)');
    if (!handle || typeof handle !== 'object') throw new Error('Missing ticker update handler');
    handle.update?.(component, { ...context, resolvedProps: { symbol: 'TEST', price: 123 } });
    expect(el.textContent).toBe('TEST  $123.00');

    // Disposing a component after activation notifies listeners and removes it from the manifest.
    disposeTicker?.();
    expect(onComponentsChanged).toHaveBeenCalledTimes(1);
    const after = buildWebCapabilities('web-tab-1', mgr);
    expect(after.components).not.toContain('StockTicker');
    expect(after.componentSpecs?.some((s) => s.name === 'StockTicker')).toBe(false);
    expect(after.a2uiRendererCapabilities['1.0'].inlineCatalogs).toEqual([catalog]);
    expect(after.catalogHash).not.toBe(caps.catalogHash);
  });

  it('includes renderer preference and inline schema changes in the registration hash', () => {
    const build = (supportedCatalogIds: string[], minimum: number) => buildClientCapabilities({
      clientId: 'tab', clientKind: 'web', components: ['Reading'],
      a2uiRendererCapabilities: {
        '1.0': {
          supportedCatalogIds,
          inlineCatalogs: [{
            catalogId: 'urn:example:readings',
            components: {
              Reading: {
                type: 'object',
                properties: { component: { const: 'Reading' }, value: { type: 'number', minimum } },
              },
            },
          }],
        },
      },
    });
    const ids = [BASIC_CATALOG_ID, ARA_CATALOG_ID];
    expect(build(ids, 0).catalogHash).not.toBe(build(ids, 1).catalogHash);
    expect(build(ids, 0).catalogHash).not.toBe(build([...ids].reverse(), 0).catalogHash);
  });

  it('preserves an explicit empty function list across advertisement and deduplication', () => {
    const client = { clientKind: 'web' as const, clientId: 'tab', components: ['Text'] };
    const minimal = buildClientCapabilities({ ...client, functions: [] });
    expect(minimal.functions).toEqual([]);
    expect(minimal.a2uiRendererCapabilities['1.0'].inlineCatalogs).toBeUndefined();
    expect(minimal.componentSpecs?.map((spec) => spec.name)).toEqual(['Text']);
    expect(minimal.catalogHash).not.toBe(buildClientCapabilities(client).catalogHash);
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
