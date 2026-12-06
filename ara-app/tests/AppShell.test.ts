import { render } from 'svelte/server';
import { describe, expect, it } from 'vitest';
import type {
  AraAppBridge,
  AraBridgeStatus,
  AraRequestInput,
  AraRequestResult,
  AraStreamEvent,
  DeepLinkTarget,
} from '../src/shared/ipc';
import AppShell from '../src/renderer/src/components/AppShell.svelte';
import { AraAppStore } from '../src/renderer/src/lib/appStore.svelte';

function makeMockBridge(
  handler: (input: AraRequestInput) => AraRequestResult,
  options?: {
    windowId?: string;
    onSubscribe?: (path: string, emit: (ev: AraStreamEvent) => void) => void;
    onOpenWindow?: (input: unknown) => void;
    onRegisterDeepLink?: (cb: (target: DeepLinkTarget) => void) => void;
  },
): AraAppBridge {
  let activeEnv = 'local';
  const envs = [
    { name: 'local', label: 'Local Lab', serverUrl: 'http://127.0.0.1:18099', hasToken: true },
    { name: 'staging', label: 'Staging', serverUrl: 'https://staging.ara.example', hasToken: false },
  ];
  const makeStatus = (): AraBridgeStatus => {
    const cur = envs.find((e) => e.name === activeEnv) ?? envs[0];
    return {
      windowId: options?.windowId ?? 'win-test',
      activeEnv: cur.name,
      environments: envs,
      serverUrl: cur.serverUrl,
      hasToken: cur.hasToken,
      storageMode: 'session-memory',
      backend: 'basic_text',
      startModule: 'fleet-ops',
      initialRecord: null,
      initialDeepLink: null,
    };
  };
  return {
    getStatus: async () => makeStatus(),
    setConnection: async () => makeStatus(),
    switchEnvironment: async (envName) => {
      activeEnv = envName;
      return makeStatus();
    },
    openWindow: async (input) => {
      options?.onOpenWindow?.(input);
      return { ok: true, windowId: 'win-tearout-2' };
    },
    request: async <T = unknown>(input: AraRequestInput) => {
      // Simulate Electron's structured-clone IPC boundary so Svelte $state proxies fail loudly.
      structuredClone(input);
      return handler(input) as AraRequestResult<T>;
    },
    subscribe: (path, onEvent) => {
      options?.onSubscribe?.(path, onEvent);
      return () => {};
    },
    streamChat: () => () => {},
    onDeepLink: (cb) => {
      options?.onRegisterDeepLink?.(cb);
      return () => {};
    },
    onEnvironmentChanged: () => () => {},
  };
}

describe('AppShell & AraAppStore Phase 3 + Phase 4 behaviors', () => {
  it('renders master-detail, dashboard, LogStream, AuditDrawer, environments, and deep links', async () => {
    const calls: AraRequestInput[] = [];
    const openedWindows: unknown[] = [];
    let emitSse: ((ev: AraStreamEvent) => void) | null = null;
    let triggerDeepLink: ((target: DeepLinkTarget) => void) | null = null;
    let runtimeId = 'rt-1';

    const bridge = makeMockBridge(
      (input) => {
        calls.push(input);
        if (input.path === '/health') return { ok: true, status: 200, data: { status: 'ok', runtimeId } };
        if (input.path === '/runtime/autonomy' && (input.method ?? 'GET') === 'GET') {
          return { ok: true, status: 200, data: { ok: true, autonomyMode: 'assist' } };
        }
        if (input.path === '/runtime/autonomy' && input.method === 'PUT') {
          const body = input.body as { mode: string };
          return { ok: true, status: 200, data: { ok: true, autonomyMode: body.mode } };
        }
        if (input.path.startsWith('/runtime/audit')) {
          return {
            ok: true,
            status: 200,
            data: {
              ok: true,
              entries: [
                {
                  seq: 1,
                  timestamp: '2026-12-06T00:00:00Z',
                  callId: 'u_1',
                  phase: 'completed',
                  scopeId: 'mod:fleet-ops',
                  viewId: 'win-1',
                  tool: 'kestra:trigger_flow_execution',
                  summary: 'Execution triggered',
                },
              ],
            },
          };
        }
        if (input.path.startsWith('/streams/logs/exec-1')) {
          return {
            ok: true,
            status: 200,
            data: {
              ok: true,
              streamId: 'exec-1',
              lines: [{ seq: 5, level: 'INFO', message: 'Pre-flight check passed' }],
              gap: { skippedFrom: 1, skippedTo: 4, missedCount: 4 },
              latestSeq: 5,
            },
          };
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
        if (input.path === '/modules/fleet-ops/mount' || input.path === '/modules/fleet-ops/surfaces') {
          return {
            ok: true,
            status: 200,
            data: {
              ok: true,
              surfaces: {
                schemaVersion: 1,
                threadId: 'mod:fleet-ops',
                canvasRev: 2,
                layout: { order: ['s1', 's2', 's3'], layoutRev: 1, userArranged: false },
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
                    surfaceId: 'exec_logs',
                    ownerKind: 'module',
                    placement: 'canvas',
                    contentRev: 1,
                    size: 'normal',
                    stale: false,
                    createdAt: '2026-12-06T00:00:00Z',
                    updatedAt: '2026-12-06T00:00:00Z',
                    payload: {
                      kind: 'a2ui',
                      title: 'Execution Logs',
                      components: [{ id: 'root', component: 'LogStream', title: 'Kestra Logs', streamId: 'exec-1' }],
                      dataModel: {},
                    },
                  },
                  {
                    instanceId: 's3',
                    surfaceId: 'ext_app',
                    ownerKind: 'module',
                    placement: 'canvas',
                    contentRev: 1,
                    size: 'normal',
                    stale: false,
                    createdAt: '2026-12-06T00:00:00Z',
                    updatedAt: '2026-12-06T00:00:00Z',
                    payload: {
                      kind: 'mcp-app',
                      title: 'Embedded Telemetry',
                      server_name: 'kestra',
                      resource_uri: 'http://127.0.0.1:8081/ui',
                    },
                  },
                ],
              },
            },
          };
        }
        if (input.path.includes('/page-state')) {
          const patch = (input.body as { patch?: Record<string, unknown> } | undefined)?.patch;
          return {
            ok: true,
            status: 200,
            data: {
              pageState: {
                data: patch
                  ? {
                      ...(patch['/selection'] ? { selection: patch['/selection'] } : {}),
                      ...(patch['/activeRecord'] !== undefined ? { activeRecord: patch['/activeRecord'] } : {}),
                    }
                  : { selection: [1] },
              },
            },
          };
        }
        return { ok: true, status: 200, data: { ok: true } };
      },
      {
        windowId: 'win-1',
        onSubscribe: (_path, emit) => {
          emitSse = emit;
        },
        onOpenWindow: (inp) => openedWindows.push(inp),
        onRegisterDeepLink: (cb) => {
          triggerDeepLink = cb;
        },
      },
    );

    const store = new AraAppStore(bridge);
    await store.bootstrap();

    expect(store.viewId).toBe('win-1');
    expect(store.connected).toBe(true);
    expect(store.tiles).toHaveLength(3);
    await store.loadLogStream('exec-1', 0);

    // Master-detail renders DataGrid + LogStream (with gap banner!) + McpAppFrame + Env selector
    const splitHtml = render(AppShell, { props: { store } }).body;
    expect(splitHtml).toContain('data-testid="stage-master-detail"');
    expect(splitHtml).toContain('Pre-flight check passed');
    expect(splitHtml).toContain('Ring overflow: missed 4 lines');
    expect(splitHtml).toContain('MCP App');
    expect(splitHtml).toContain('Local Lab');
    expect(splitHtml).toContain('Tear Out');

    // Tear-out window IPC
    await store.tearOutModule();
    expect(openedWindows).toHaveLength(1);

    // Deep link navigation is read-only (updates route, executes no surface-action)
    expect(triggerDeepLink).not.toBeNull();
    await store.handleDeepLink({ env: 'staging', moduleId: 'fleet-ops', recordId: '7' });
    expect(store.activeRoute).toBe('env/staging/module/fleet-ops/record/7');
    expect(calls.some((c) => c.path.includes('surface-action'))).toBe(false);

    // Audit drawer renders entries
    store.toggleAudit();
    await store.refreshAudit();
    const auditHtml = render(AppShell, { props: { store } }).body;
    expect(auditHtml).toContain('aria-label="Audit Ledger"');
    expect(auditHtml).toContain('kestra:trigger_flow_execution');

    // Reconnect reconciliation after runtime restart preserves view state!
    expect(emitSse).not.toBeNull();
    runtimeId = 'rt-2';
    await store.reconcileAfterReconnect();
    expect(store.runtimeId).toBe('rt-2');
    expect(store.connected).toBe(true);
    expect(store.activeRecordId).toBe(7);

    store.destroy();
  });
});
