// @vitest-environment happy-dom
import { flushSync, mount, unmount } from 'svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { SurfaceRecord } from '@ara/ui/protocol/canvas';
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
    mcp?: AraAppBridge['mcp'];
    onStream?: AraAppBridge['streamChat'];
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
    mcp: options?.mcp ?? {
      list: async () => ({ servers: [], allowStdio: true }),
      upsert: async () => ({ ok: true, servers: [], allowStdio: true }),
      remove: async () => ({ ok: true, servers: [], allowStdio: true }),
      setEnabled: async () => ({ ok: true, servers: [], allowStdio: true }),
      reconnect: async () => ({ servers: [], allowStdio: true }),
      syncCredentials: async () => {},
    },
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
    streamChat: options?.onStream ?? (() => () => {}),
    onDeepLink: (cb) => {
      options?.onRegisterDeepLink?.(cb);
      return () => {};
    },
    onEnvironmentChanged: () => () => {},
  };
}

const roots: Array<{ store: AraAppStore; target: HTMLElement; app: ReturnType<typeof mount> }> = [];

function mountShell(store: AraAppStore) {
  const target = document.createElement('div');
  document.body.append(target);
  const app = mount(AppShell, { target, props: { store } });
  roots.push({ app, store, target });
  flushSync();
  return target;
}

function button(target: ParentNode, label: string): HTMLButtonElement {
  const match = [...target.querySelectorAll('button')].find((candidate) => candidate.textContent?.trim() === label);
  if (!match) throw new Error(`Missing button ${label}`);
  return match;
}

function click(element: HTMLElement) {
  flushSync(() => element.click());
}

function field<T extends HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>(target: ParentNode, label: string): T {
  const match = [...target.querySelectorAll('label')].find((candidate) => candidate.textContent?.trim() === label);
  if (!match?.control) throw new Error(`Missing form field ${label}`);
  return match.control as T;
}

function setField(element: HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement, value: string) {
  flushSync(() => {
    element.value = value;
    element.dispatchEvent(new Event(element instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }));
  });
}

afterEach(async () => {
  for (const { app, store, target } of roots.splice(0)) {
    await unmount(app);
    store.destroy();
    target.remove();
  }
});

describe('AppShell & AraAppStore',  () => {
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
                  tool: 'workbench:run_job',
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
                      components: [{ id: 'root', component: 'LogStream', title: 'Job Logs', streamId: 'exec-1' }],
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
                      server_name: 'workbench',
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
    const root = mountShell(store);
    const splitHtml = root.innerHTML;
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
    flushSync();
    const auditHtml = root.innerHTML;
    expect(auditHtml).toContain('aria-label="Audit Ledger"');
    expect(auditHtml).toContain('workbench:run_job');

    // Reconnect reconciliation after runtime restart preserves view state!
    expect(emitSse).not.toBeNull();
    runtimeId = 'rt-2';
    await store.reconcileAfterReconnect();
    expect(store.runtimeId).toBe('rt-2');
    expect(store.connected).toBe(true);
    expect(store.activeRecordId).toBe(7);

  });
});

const visualTile: SurfaceRecord = {
  instanceId: 'tile-viz', surfaceId: 'fleet-summary', ownerKind: 'model', placement: 'canvas',
  size: 'wide', contentRev: 1, stale: false, createdAt: '', updatedAt: '',
  payload: {
    kind: 'a2ui', title: 'Fleet overview',
    components: [
      { id: 'root', component: 'Column', children: ['tabs'] },
      { id: 'tabs', component: 'Tabs', tabs: [
        { title: 'Summary', child: 'summary' }, { title: 'Trends', child: 'trend' },
      ] },
      { id: 'summary', component: 'Column', children: ['metric', 'segments'] },
      { id: 'metric', component: 'Metric', label: 'Healthy nodes', value: '24', delta: '+3', sparkline: [15, 18, 24] },
      { id: 'segments', component: 'SegmentedBar', title: 'Fleet by health', segments: [
        { label: 'Healthy', value: 24 }, { label: 'Offline', value: 3 },
      ] },
      { id: 'trend', component: 'Chart', chartType: 'bar', title: 'Hourly traffic', data: [
        { hour: '09:00', requests: 4 }, { hour: '10:00', requests: 20 },
      ], xKey: 'hour', series: [{ key: 'requests', label: 'Requests' }], xLabel: 'Hour' },
    ],
    toolBindings: { refresh: { tool: 'fleet:list_nodes', onLoad: true } },
  },
};

function projection(threadId: string, rev = 1, surfaces = [visualTile]) {
  return { schemaVersion: 1, threadId, canvasRev: rev, layout: { order: surfaces.map((tile) => tile.instanceId) }, surfaces };
}

const ok = (data: unknown): AraRequestResult => ({ ok: true, status: 200, data });
const missing = (): AraRequestResult => ({ ok: false, status: 404, data: null });

function studioFixture(options: {
  windowId?: string;
  mcp?: AraAppBridge['mcp'];
  extra?: (input: AraRequestInput) => AraRequestResult | undefined;
  syncCredentials?: AraAppBridge['mcp']['syncCredentials'];
} = {}) {
  const calls: AraRequestInput[] = [];
  const sync = vi.fn(async (id: string) => options.syncCredentials?.(id));
  const streams: Array<{ body: Record<string, unknown>; emit: (event: AraStreamEvent) => void }> = [];
  const subscribers = new Map<string, (event: AraStreamEvent) => void>();
  const templates = [{ name: 'fleet-ops', title: 'Fleet Ops', kind: 'live_module' }];
  let pageRev = 5;
  let selection: number[] = [3, 5];
  let currentTiles = [visualTile];
  const bridge = makeMockBridge((input) => {
    calls.push(input);
    const override = options.extra?.(input);
    if (override) return override;
    if (input.path === '/health') return ok({ runtimeId: 'runtime1' });
    if (input.path === '/runtime/autonomy') return ok({ autonomyMode: 'observe' });
    if (input.path === '/canvases/templates') return ok({ templates });
    if (input.path.endsWith('/mount')) {
      expect(sync).toHaveBeenCalledWith('runtime1');
      return ok({ surfaces: projection('mod:fleet-ops') });
    }
    if (input.path === '/sessions' && input.method === 'POST') {
      return ok({ summary: { session_id: (input.body as { sessionId?: string })?.sessionId ?? 'chat-new' } });
    }
    if (input.path.startsWith('/sessions?')) return ok({ sessions: [
      { session_id: 'codriver-fleet-ops', title: 'Hidden legacy CoDriver session' },
      { session_id: 'codriver-fleet-ops-win-test', title: 'Hidden CoDriver session' },
      { session_id: 'thread-1', title: 'Fleet chat' },
    ] });
    if (input.path.endsWith('/page-state')) {
      if (input.method === 'PATCH') {
        pageRev++;
        const body = input.body as { patch: { '/selection'?: number[] } };
        selection = body.patch['/selection'] ?? selection;
      }
      return ok({ pageState: { pageRev, data: { selection, filters: { region: 'east' }, activeRecord: 3 } } });
    }
    if (input.path === '/threads/thread-1/snapshot') return ok({
      threadId: 'thread-1', lastSeq: 4, snapshot: {
        type: 'MESSAGES_SNAPSHOT', messages: [{ id: 'a', role: 'assistant', content: 'Here is your fleet.' }],
      },
      liveEvents: [], pendingAskUser: null,
    });
    if (input.path === '/threads/thread-1/surfaces') return ok(projection('thread-1', 3, currentTiles));
    if (input.path.startsWith('/ask-user/') || input.path.endsWith('/presence')) return ok({ ok: true });
    return missing();
  }, {
    mcp: options.mcp,
    windowId: options.windowId,
    onSubscribe: (path, emit) => { subscribers.set(path, emit); },
    onStream: (body, emit) => {
      structuredClone(body);
      streams.push({ body, emit });
      return () => {};
    },
  });
  bridge.mcp.syncCredentials = sync;
  return { store: new AraAppStore(bridge), calls, streams, subscribers, sync, templates, setTiles: (tiles: SurfaceRecord[]) => { currentTiles = tiles; } };
}

describe('Wave 2 console workspaces', () => {
  it.each([401, 404, 405, 409])('stays connected when credential sync receives HTTP %i', async (status) => {
    const { store, sync } = studioFixture({
      syncCredentials: async () => { throw new Error(`Ara MCP request failed (HTTP ${status}).`); },
    });
    try {
      await store.bootstrap();
      expect(store.connected).toBe(true);
      expect(store.activeModuleId).toBe('fleet-ops');
      expect(store.notice).toEqual({ tone: 'warn', text: expect.stringContaining(`HTTP ${status}`) });
      expect(store.mcp.hasErrors).toBe(true);
      expect(store.mcp.syncWarning).toContain('credentials could not be synchronized');
      await store.reconcileAfterReconnect();
      expect(store.connected).toBe(true);
      expect(sync).toHaveBeenCalledTimes(1);
    } finally {
      store.destroy();
    }
  });

  it('opens the same module in two independent CoDriver sessions', async () => {
    const first = studioFixture({ windowId: 'win-1' });
    const second = studioFixture({ windowId: 'win-2' });
    try {
      await Promise.all([first.store.bootstrap(), second.store.bootstrap()]);
      await Promise.all([first.store.sendCopilotPrompt('First window'), second.store.sendCopilotPrompt('Second window')]);
      const firstId = 'codriver-fleet-ops-win-1';
      const secondId = 'codriver-fleet-ops-win-2';
      expect(first.streams[0].body.threadId).toBe(firstId);
      expect(second.streams[0].body.threadId).toBe(secondId);
      expect(first.calls.some((call) => call.path === `/threads/${firstId}/snapshot`)).toBe(true);
      expect(second.calls.some((call) => call.path === `/threads/${secondId}/snapshot`)).toBe(true);
      expect(first.store.recentChats.map((chat) => chat.session_id)).toEqual(['thread-1']);
      expect(second.store.recentChats.map((chat) => chat.session_id)).toEqual(['thread-1']);
      expect(first.store.codriverSession.items).toContainEqual(expect.objectContaining({ text: 'First window' }));
      expect(second.store.codriverSession.items).toContainEqual(expect.objectContaining({ text: 'Second window' }));
      const prompt = {
        streamId: 'run', kind: 'event' as const, data: { type: 'CUSTOM', name: 'ara.ask_user', value: {
          threadId: firstId, request_id: 'ask-first',
          questions: [{ header: 'Region', question: 'Which region?', options: [] }],
        } },
      };
      first.streams[0].emit(prompt);
      second.streams[0].emit(prompt);
      expect(first.store.codriverSession.askUser?.request_id).toBe('ask-first');
      expect(second.store.codriverSession.askUser).toBeNull();
    } finally {
      first.store.destroy();
      second.store.destroy();
    }
  });

  it('focuses a clean draft on new chat and sends a starter through the console session', async () => {
    const { store, streams } = studioFixture();
    await store.bootstrap();
    const root = mountShell(store);
    click(button(root, '+ New chat'));
    const draft = field<HTMLTextAreaElement>(root, 'Message');
    expect(document.activeElement).toBe(draft);
    setField(draft, 'unfinished message');
    click(button(root, '+ New chat'));
    expect(field<HTMLTextAreaElement>(root, 'Message').value).toBe('');
    click(button(root, 'List my connected tools'));
    await vi.waitFor(() => expect(streams).toHaveLength(1));
    expect(streams[0].body).toMatchObject({
      forwardedProps: { ara: { agent: 'console', clientId: store.viewId } },
      messages: [{ content: 'List my connected tools' }],
    });
    expect(root.querySelector('[aria-label="Getting started"]')).toBeNull();
  });

  it('keeps following late layout changes until the reader scrolls up', async () => {
    const { store } = studioFixture();
    await store.bootstrap();
    await store.openChat('thread-1');
    const root = mountShell(store);
    const log = root.querySelector<HTMLElement>('[role="log"]')!;
    Object.defineProperties(log, { scrollHeight: { value: 900 }, clientHeight: { value: 300 } });
    const scroll = (top: number) => flushSync(() => {
      log.scrollTop = top;
      log.dispatchEvent(new Event('scroll'));
    });
    scroll(400); // A previous bottom after more content arrived.
    expect(root.querySelector('.latest')).toBeNull();
    scroll(150);
    const latest = root.querySelector<HTMLButtonElement>('.latest')!;
    expect(latest).toBeTruthy();
    click(latest);
    expect(log.scrollTop).toBeGreaterThanOrEqual(600);
    expect(root.querySelector('.latest')).toBeNull();
  });

  it('renders shared visualizers, hydrates a recent chat, and switches to a blank Dynamic Canvas', async () => {
    const { store, subscribers } = studioFixture();
    await store.bootstrap();
    const root = mountShell(store);
    expect(root.textContent).toContain('Healthy nodes');
    expect(root.textContent).toContain('+3');
    expect(root.querySelector('[aria-label="Healthy nodes: 24, +3"] svg path')?.getAttribute('d')).toMatch(/^M.*L/);
    expect(root.textContent).toContain('Fleet by health');
    expect(root.textContent).toContain('Offline');
    click(button(root, 'Trends'));
    await vi.waitFor(() => expect(root.querySelector('[aria-label="Hourly traffic"]')).toBeTruthy(), { timeout: 10_000 });
    expect(root.textContent).toContain('X: Hour');
    expect(root.textContent).not.toContain('Hidden CoDriver session');

    click(button(root, 'Fleet chat'));
    await vi.waitFor(() => expect(root.textContent).toContain('Here is your fleet.'));
    expect(root.textContent).toContain('Dynamic Canvas');
    expect(root.querySelector('[data-testid="tearout-trigger"]')).toBeNull();
    expect(root.querySelector('[data-testid="copilot-trigger"]')).toBeNull();
    expect(subscribers.has('/events?thread_id=thread-1')).toBe(true);
    click(button(root, '+ New chat'));
    expect(root.textContent).toContain('Ask Ara to build a live view from your MCP tools');
    expect(button(root, 'Save').disabled).toBe(true);
    click(button(root, 'Fleet Ops'));
    await vi.waitFor(() => expect(root.textContent).toContain('Healthy nodes'));
  }, 15_000);

  it('requires binding review, replaces only after a conflict, and saves a snapshot with data', async () => {
    const fixture = studioFixture({ extra: (input) => {
      if (!input.path.endsWith('/save-template')) return;
      const body = input.body as { name: string; liveModule: boolean; overwrite: boolean };
      if (body.liveModule && !body.overwrite) return { ok: false, status: 409, data: { code: 'already_exists' } };
      return ok({ name: body.name });
    } });
    await fixture.store.bootstrap();
    const root = mountShell(fixture.store);
    await fixture.store.openChat('thread-1');
    flushSync();
    click(button(root, 'Save'));
    let dialog = root.querySelector<HTMLDialogElement>('dialog[open]')!;
    expect(dialog.querySelector('h1')?.textContent).toBe('Save canvas as module');
    expect(dialog.textContent).toContain('1 of 1 tiles have live bindings');
    expect(dialog.textContent).toContain('fleet:list_nodes');
    setField(field(dialog, 'Title'), 'Daily Fleet');
    expect(field<HTMLInputElement>(dialog, 'I reviewed these bindings').required).toBe(true);
    click(field<HTMLInputElement>(dialog, 'I reviewed these bindings'));
    click(button(dialog, 'Save module'));
    await vi.waitFor(() => expect(dialog.textContent).toContain('A module with this name already exists.'));
    click(button(dialog, 'Replace existing'));
    await vi.waitFor(() => expect(root.textContent).toContain('Saved Daily Fleet.'));
    expect(fixture.calls.filter((call) => call.path.endsWith('/save-template')).map((call) => call.body)).toEqual([
      { title: 'Daily Fleet', name: 'daily-fleet', description: '', liveModule: true, snapshot: false, includeData: false, operatorReviewed: true, overwrite: false },
      { title: 'Daily Fleet', name: 'daily-fleet', description: '', liveModule: true, snapshot: false, includeData: false, operatorReviewed: true, overwrite: true },
    ]);
    expect(button(root, 'Open module')).toBeTruthy();
    await vi.waitFor(() => expect(root.querySelector('dialog[open]')).toBeNull());
    const { toolBindings: _removed, ...staticPayload } = visualTile.payload as Extract<SurfaceRecord['payload'], { kind: 'a2ui' }>;
    fixture.setTiles([{ ...visualTile, payload: staticPayload }]);
    await fixture.store.refreshSurfaces();
    flushSync();
    click(button(root, 'Save'));
    dialog = root.querySelector<HTMLDialogElement>('dialog[open]')!;
    expect(dialog.querySelector<HTMLInputElement>('input[type="radio"]:disabled')).toBeTruthy();
    expect(dialog.textContent).toContain('0 of 1 tiles have live bindings');
    setField(field(dialog, 'Title'), 'Fleet Snapshot');
    click(button(dialog, 'Save module'));
    await vi.waitFor(() => expect(root.textContent).toContain('Saved Fleet Snapshot.'));
    expect(fixture.calls.findLast((call) => call.path.endsWith('/save-template'))?.body).toMatchObject({
      snapshot: true, liveModule: false, includeData: true, operatorReviewed: false,
    });
  });

  it('sends CoDriver context after PageState patches, opens on AskUser, and shows tile activity', async () => {
    const { store, streams, calls } = studioFixture();
    await store.bootstrap();
    const root = mountShell(store);
    click(button(root, 'Copilot'));
    const message = field<HTMLTextAreaElement>(root, 'Copilot message');
    store.mirrorSelection([12, 13, 14]);
    setField(message, 'Summarize these nodes');
    message.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    await vi.waitFor(() => expect(streams).toHaveLength(1));
    expect(streams[0].body).toMatchObject({
      threadId: 'codriver-fleet-ops-win-test',
      forwardedProps: { ara: { agent: 'console', coDriver: { moduleId: 'fleet-ops', viewId: 'win-test', pageRev: 6 } } },
      messages: [{ content: 'Summarize these nodes' }],
    });
    expect(calls.find((call) => call.path === '/sessions' && call.method === 'POST')?.body).toMatchObject({
      sessionId: 'codriver-fleet-ops-win-test',
    });
    expect(root.textContent).toContain('3 selected');
    click(button(root.querySelector('aside[aria-label="Docked Copilot"]')!, 'Close'));
    const emit = (name: string, value: unknown) => flushSync(() => streams[0].emit({
      streamId: 'run', kind: 'event', data: { type: 'CUSTOM', name, value },
    }));
    emit('ara.canvas.activity', { threadId: 'codriver-fleet-ops-win-test', instanceId: 'tile-viz', callId: 'call1', tool: 'fleet:list_nodes', phase: 'running' });
    expect(root.querySelector('[data-surface-id="fleet-summary"]')?.textContent).toContain('Ara · fleet:list_nodes');
    emit('ara.ask_user', { threadId: 'codriver-fleet-ops-win-test', request_id: 'ask1', questions: [{
      header: 'Region', question: 'Which region?', options: [{ label: 'East', description: 'East cluster' }],
    }] });
    expect(root.querySelector('aside[aria-label="Docked Copilot"]')).toBeTruthy();
    expect(field<HTMLTextAreaElement>(root, 'Copilot message').disabled).toBe(true);
    expect(root.textContent).toContain('East cluster');
    click(field<HTMLInputElement>(root, 'East'));
    click(button(root, 'Submit'));
    await vi.waitFor(() => expect(root.textContent).not.toContain('Which region?'));
    expect(calls.find((call) => call.path === '/ask-user/ask1')?.body).toEqual({
      answers: { Region: ['East'] }, custom_answers: {}, cancelled: false,
    });
    emit('ara.canvas.activity', { threadId: 'codriver-fleet-ops-win-test', instanceId: 'tile-viz', callId: 'call1', tool: 'fleet:list_nodes', phase: 'completed' });
    expect(root.querySelector('[data-activity="completed"]')?.textContent).toContain('Complete');
  });

  it('opens Connections tabs and submits write-only credentials without exposing them on edit', async () => {
    const summary = {
      name: 'reports', scope: 'user' as const, transport: 'http' as const, target: 'https://mcp.example/rpc',
      enabled: true, state: 'connected', toolCount: 2, lastError: null, errorCode: null,
      managedSecrets: true, headerNames: ['session'], envNames: [], targetDigest: 'abcd', hasCredentials: true, hasLiteralCredentials: false,
    };
    let listed: typeof summary[] = [];
    const mcp: AraAppBridge['mcp'] = {
      list: async () => ({ servers: listed, allowStdio: false }),
      upsert: vi.fn<AraAppBridge['mcp']['upsert']>()
        .mockRejectedValueOnce(new Error('The server rejected these changes.'))
        .mockImplementation(async () => { listed = [summary]; return { ok: true, servers: listed, allowStdio: false }; }),
      remove: async () => ({ ok: true, servers: [], allowStdio: false }),
      reconnect: async () => ({ servers: listed, allowStdio: false }),
      setEnabled: async () => ({ ok: true, servers: listed, allowStdio: false }),
      syncCredentials: async () => {},
    };
    const { store } = studioFixture({ mcp });
    await store.bootstrap();
    const root = mountShell(store);
    click(button(root, 'Connections'));
    const dialog = root.querySelector<HTMLDialogElement>('dialog[open]')!;
    expect(dialog.querySelector('h1')?.textContent).toBe('Connections');
    click(button(dialog, 'Ara Server'));
    expect(field<HTMLInputElement>(dialog, 'Bearer token').type).toBe('password');
    click(button(dialog, 'MCP Servers'));
    await vi.waitFor(() => expect(button(dialog, 'Add MCP server').disabled).toBe(false));
    click(button(dialog, 'Add MCP server'));
    expect(button(dialog, 'Stdio').disabled).toBe(true);
    expect(dialog.textContent).toContain('Session memory mode: secrets stay in memory until restart.');
    setField(field(dialog, 'Server name'), 'reports');
    setField(field(dialog, 'MCP URL'), 'https://mcp.example/rpc');
    setField(field(dialog, 'Authentication'), 'headers');
    click(button(dialog, 'Add header'));
    setField(field(dialog, 'Header name'), 'session');
    const password = field<HTMLInputElement>(dialog, 'Header value');
    expect(password.type).toBe('password');
    setField(password, 'private-key-value');
    click(button(dialog, 'Add server'));
    await vi.waitFor(() => expect(dialog.textContent).toContain('The server rejected these changes.'));
    expect(password.value).toBe('private-key-value');
    click(button(dialog, 'Add server'));
    await vi.waitFor(() => expect(dialog.textContent).toContain('2 tools'));
    expect(mcp.upsert).toHaveBeenCalledWith({
      name: 'reports', transport: 'http', url: 'https://mcp.example/rpc', enabled: true, managedSecrets: true,
      headerNames: ['session'], headerSecrets: { session: 'private-key-value' },
    });
    click(button(dialog, 'Edit'));
    const edit = field<HTMLInputElement>(dialog, 'Header value');
    expect(edit.value).toBe('');
    expect(edit.placeholder).toContain('leave blank to keep');
    expect(field<HTMLInputElement>(dialog, 'Server name').readOnly).toBe(true);
    click(button(dialog, 'Clear'));
    click(button(dialog, 'Save changes'));
    await vi.waitFor(() => expect(mcp.upsert).toHaveBeenCalledTimes(3));
    expect(mcp.upsert).toHaveBeenLastCalledWith(expect.objectContaining({ headerSecrets: { session: null } }));
    click(button(dialog, 'Close'));
    await vi.waitFor(() => expect(root.querySelector('dialog[open]')).toBeNull());
  });

  it('locks Assist when host autonomyCeiling is observe and routes console chat to the console agent', async () => {
    const streams: Array<{ body: Record<string, unknown> }> = [];
    const bridge = makeMockBridge(
      (input) => {
        if (input.path === '/health') return { ok: true, status: 200, data: { runtimeId: 'rt-ro' } };
        if (input.path === '/runtime/autonomy') {
          return { ok: true, status: 200, data: { autonomyMode: 'observe', autonomyCeiling: 'observe' } };
        }
        if (input.path === '/canvas/templates') return { ok: true, status: 200, data: { templates: [] } };
        if (input.path === '/sessions' && input.method === 'POST') return { ok: true, status: 201, data: { session_id: 'chat-1' } };
        if (input.path === '/sessions') return { ok: true, status: 200, data: { sessions: [] } };
        return { ok: true, status: 200, data: {} };
      },
      {
        onStream: (body) => {
          streams.push({ body });
          return () => {};
        },
      },
    );
    const store = new AraAppStore(bridge, 'win-ro');
    await store.bootstrap();
    const root = mountShell(store);
    expect(root.querySelector<HTMLButtonElement>('[data-testid="autonomy-assist"]')?.disabled).toBe(true);
    const input = field<HTMLTextAreaElement>(root, 'Message');
    setField(input, 'Check sites');
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    await vi.waitFor(() => expect(streams).toHaveLength(1));
    expect(streams[0].body).toMatchObject({ forwardedProps: { ara: { agent: 'console' } } });
  });
});
