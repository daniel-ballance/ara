import { render } from 'svelte/server';
import { describe, expect, it } from 'vitest';
import type { AraAppBridge, AraRequestInput, AraRequestResult } from '../src/shared/ipc';
import AppShell from '../src/renderer/src/components/AppShell.svelte';
import { AraAppStore } from '../src/renderer/src/lib/appStore.svelte';

function makeMockBridge(
  handler: (input: AraRequestInput) => AraRequestResult,
): AraAppBridge {
  return {
    getStatus: async () => ({
      serverUrl: 'http://127.0.0.1:18099',
      hasToken: true,
      storageMode: 'session-memory',
      backend: 'basic_text',
      startModule: 'fleet-ops',
    }),
    setConnection: async (input) => ({
      serverUrl: input.serverUrl,
      hasToken: Boolean(input.token),
      storageMode: 'session-memory',
      backend: 'basic_text',
      startModule: null,
    }),
    request: async <T = unknown>(input: AraRequestInput) => {
      // Simulate Electron's structured-clone IPC boundary so Svelte $state proxies fail loudly.
      structuredClone(input);
      return handler(input) as AraRequestResult<T>;
    },
    subscribe: () => () => {},
    streamChat: () => () => {},
  };
}

describe('AppShell & AraAppStore', () => {
  it('renders master-detail and dashboard layouts, autonomy toggle, storage badge, and copilot drawer', async () => {
    const calls: AraRequestInput[] = [];
    const bridge = makeMockBridge((input) => {
      calls.push(input);
      if (input.path === '/health') return { ok: true, status: 200, data: { status: 'ok' } };
      if (input.path === '/runtime/autonomy' && (input.method ?? 'GET') === 'GET') {
        return { ok: true, status: 200, data: { ok: true, autonomyMode: 'assist' } };
      }
      if (input.path === '/runtime/autonomy' && input.method === 'PUT') {
        const body = input.body as { mode: string };
        return { ok: true, status: 200, data: { ok: true, autonomyMode: body.mode } };
      }
      if (input.path === '/canvases/templates') {
        return {
          ok: true,
          status: 200,
          data: {
            templates: [
              { name: 'fleet-ops', title: 'Fleet Maintenance Ops', description: 'Ops', kind: 'live_module' },
            ],
          },
        };
      }
      if (input.path === '/modules/fleet-ops/mount') {
        return {
          ok: true,
          status: 200,
          data: {
            ok: true,
            surfaces: {
              schemaVersion: 1,
              threadId: 'mod:fleet-ops',
              canvasRev: 1,
              layout: { order: ['s1', 's2'], layoutRev: 1, userArranged: false },
              surfaces: [
                {
                  instanceId: 's1',
                  surfaceId: 'devices_grid',
                  ownerKind: 'module',
                  placement: 'canvas',
                  contentRev: 1,
                  size: 'wide',
                  stale: false,
                  createdAt: '2026-12-06T00:00:00Z',
                  updatedAt: '2026-12-06T00:00:00Z',
                  payload: {
                    kind: 'a2ui',
                    title: 'Devices',
                    components: [
                      {
                        id: 'root',
                        component: 'DataGrid',
                        title: 'Fleet Devices',
                        rowKey: 'device_id',
                        selectionMode: 'multi',
                        columns: [{ key: 'name', label: 'Name' }],
                        rows: { '@path': '/devices' },
                        selectedIds: { '@path': '@page/selection' },
                      },
                    ],
                    dataModel: { devices: [{ device_id: 1, name: 'nyc-edge-01' }] },
                  },
                },
                {
                  instanceId: 's2',
                  surfaceId: 'device_detail',
                  ownerKind: 'module',
                  placement: 'canvas',
                  contentRev: 1,
                  size: 'normal',
                  stale: false,
                  createdAt: '2026-12-06T00:00:00Z',
                  updatedAt: '2026-12-06T00:00:00Z',
                  payload: {
                    kind: 'a2ui',
                    title: 'Device Inspector',
                    components: [
                      {
                        id: 'root',
                        component: 'RecordView',
                        title: 'Selected Device',
                        record: { '@path': '/record' },
                        sections: [{ title: 'Identity', fields: [{ key: 'name', label: 'Name' }] }],
                      },
                    ],
                    dataModel: { record: { name: 'nyc-edge-01' } },
                  },
                },
              ],
            },
          },
        };
      }
      if (input.path.includes('/page-state')) {
        return { ok: true, status: 200, data: { pageState: { data: { selection: [1] } } } };
      }
      return { ok: true, status: 200, data: { ok: true } };
    });

    const store = new AraAppStore(bridge, 'win-test');
    await store.bootstrap();

    expect(store.connected).toBe(true);
    expect(store.activeRoute).toBe('module/fleet-ops');
    expect(store.tiles).toHaveLength(2);

    // Master-detail view renders split stage with DataGrid + RecordView.
    const splitHtml = render(AppShell, { props: { store } }).body;
    expect(splitHtml).toContain('data-testid="stage-master-detail"');
    expect(splitHtml).toContain('Session Memory');
    expect(splitHtml).toContain('nyc-edge-01');
    expect(splitHtml).toContain('Interact');

    // Activating a record updates stable record route independently of bulk selection.
    store.activateRecord(1);
    expect(store.activeRoute).toBe('module/fleet-ops/record/1');

    // Switching to dashboard layout and opening Copilot renders both.
    store.setLayoutMode('dashboard');
    store.toggleCopilot();
    await store.setAutonomyMode('observe');
    const dashHtml = render(AppShell, { props: { store } }).body;
    expect(dashHtml).toContain('data-testid="stage-dashboard"');
    expect(dashHtml).toContain('aria-label="Docked Copilot"');
    expect(dashHtml).toContain('Observe mode enabled');

    store.destroy();
    expect(calls.some((c) => c.path === '/runtime/autonomy' && c.method === 'PUT')).toBe(true);
  });
});
