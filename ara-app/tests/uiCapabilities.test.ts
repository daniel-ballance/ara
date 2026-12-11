import { ARA_CATALOG_ID, BASIC_CATALOG_ID } from '@ara/ui/protocol';
import { describe, expect, it, vi } from 'vitest';
import { validateApiPath } from '../src/main/transport';
import { buildAppCapabilities, syncAppCapabilities } from '../src/renderer/src/lib/uiCapabilities';
import type { AraAppBridge } from '../src/shared/ipc';

describe('ara-app UI capability advertisement', () => {
  it('advertises OperationalSurface components including LogStream and excluding Icon', () => {
    const caps = buildAppCapabilities('win-main');
    expect(caps.clientId).toBe('win-main');
    expect(caps.clientKind).toBe('app');
    expect(caps.a2uiRendererCapabilities['1.0'].supportedCatalogIds).toEqual([BASIC_CATALOG_ID, ARA_CATALOG_ID]);
    expect(caps.a2uiRendererCapabilities['1.0'].inlineCatalogs![0].components.Chart.description).toContain('donut');
    expect(caps.componentSpecs?.some((s) => s.name === 'Icon')).toBe(false);
    expect(caps.components).toContain('DataGrid');
    expect(caps.components).toContain('RecordView');
    expect(caps.components).toContain('ActionForm');
    expect(caps.components).toContain('LogStream');
    expect(caps.components).not.toContain('Icon');
    expect(caps.features).toMatchObject({ markdown: false, remoteMedia: false, operationalConsole: true });
    expect(caps.componentSpecs?.some((s) => s.name === 'Text')).toBe(true);
  });

  it('allows /ui/capabilities paths in Electron main transport and blocks traversal', () => {
    expect(validateApiPath('/ui/capabilities')).toBe('/ui/capabilities');
    expect(validateApiPath('/ui/capabilities/win-main')).toBe('/ui/capabilities/win-main');
    expect(() => validateApiPath('/ui/capabilities/../secret')).toThrow();
  });

  it('PUTs capability manifest through the preload bridge', async () => {
    const request = vi.fn(async () => ({ ok: true, status: 200, data: { ok: true } }));
    const bridge = { request } as unknown as AraAppBridge;
    await syncAppCapabilities(bridge, 'win-42');
    expect(request).toHaveBeenCalledWith({
      method: 'PUT',
      path: '/ui/capabilities',
      body: expect.objectContaining({ clientId: 'win-42', clientKind: 'app' }),
    });
  });
});
