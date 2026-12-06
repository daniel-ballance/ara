import { NOTICE_EVENT_NAME } from '../protocol';
import { beforeEach, expect, it, vi } from 'vitest';
import { createFakeBrowserEnv, makeHangingSseResponse, fakeServer, stream, defaultBrowserResponse } from './testHelpers';
import { WorkbenchStore } from './workbench.svelte';

const harness = fakeServer();
const { server } = harness;
let workbench: WorkbenchStore;
beforeEach(() => { workbench = harness.workbench; });

it.each([
  ['installed PWA', true],
  ['browser tab', false],
])('restores last active project, thread, and unsent composer draft on relaunch at / (%s)', async (_label, standalone) => {
  const env = createFakeBrowserEnv({ standalone, hash: '' });
  const projects = [
    {
      id: 'proj-a', name: 'Workspace A', path: '/a', agent: 'ara',
      is_scratch: false, is_primary: true, color: 'blue', baseUrl: '',
    },
    {
      id: 'proj-b', name: 'Workspace B', path: '/b', agent: 'ara',
      is_scratch: false, is_primary: false, color: 'green', baseUrl: '/p/proj-b',
    },
  ];
  const makeFetch = () =>
    vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input);
      if (url.endsWith('/health')) {
        return Response.json({
          status: 'ok', threadId: 'fresh-id', model: 'm', contextWindow: 128000,
          permissionMode: 'auto', activeThreads: [], lastSeq: 10,
          hubEnabled: true, primaryProjectId: 'proj-a', projects,
        });
      }
      if (url.includes('/threads/events')) return makeHangingSseResponse(init?.signal);
      if (url.includes('/threads/thread-rich/snapshot')) {
        return Response.json({
          threadId: 'thread-rich', status: 'idle', lastSeq: 10,
          summary: { session_id: 'thread-rich', title: 'Rich thread', created_at: '', updated_at: '', message_count: 1 },
          snapshot: { type: 'MESSAGES_SNAPSHOT', messages: [{ id: 'u1', role: 'user', content: 'Hello rich' }] },
          liveEvents: [], pendingInterrupts: [], pendingAskUser: null, queue: [],
        });
      }
      return defaultBrowserResponse(url);
    });

  // First PWA session: select a secondary project thread and type a draft.
  vi.stubGlobal('fetch', makeFetch());
  const first = new WorkbenchStore({ draftDebounceMs: 10 });
  await first.connect();
  await first.selectThread('proj-b', 'thread-rich');
  first.composerDraft = 'Unsent draft surviving kill';
  // Simulate iOS backgrounding before debounce completes -> must flush immediately.
  env.setVisibility('hidden');
  first.disconnect();

  // Cold relaunch at start_url="/" (empty hash, standalone display mode).
  env.setVisibility('visible');
  window.location.hash = '';
  vi.stubGlobal('fetch', makeFetch());
  const second = new WorkbenchStore({ draftDebounceMs: 10 });
  await second.connect();

  expect(second.activeProjectId).toBe('proj-b');
  expect(second.activeThreadId).toBe('thread-rich');
  expect(second.items).toContainEqual(expect.objectContaining({ kind: 'user', text: 'Hello rich' }));
  expect(second.composerDraft).toBe('Unsent draft surviving kill');
  second.disconnect();
});

it('prefers a deep-link URL hash over persisted standalone route and clears drafts on send', async () => {
  const env = createFakeBrowserEnv({ standalone: true, hash: '#/p/proj-a/t/deep-link' });
  env.local.setItem('ara.web.lastRoute', JSON.stringify({ projectId: 'proj-a', threadId: 'old-thread' }));
  env.local.setItem('ara.web.drafts', JSON.stringify({ 'proj-a:deep-link': { text: 'Draft to send', updatedAt: Date.now() } }));

  vi.stubGlobal(
    'fetch',
    vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input);
      if (url.endsWith('/health')) {
        return Response.json({
          status: 'ok', threadId: 'fresh-id', model: 'm', contextWindow: 128000,
          permissionMode: 'auto', activeThreads: [], lastSeq: 1,
          hubEnabled: true, primaryProjectId: 'proj-a',
          projects: [{ id: 'proj-a', name: 'A', path: '/a', agent: 'ara', is_scratch: false, is_primary: true, color: 'blue', baseUrl: '' }],
        });
      }
      if (url.includes('/threads/events')) return makeHangingSseResponse(init?.signal);
      if (url.includes('/snapshot')) {
        return Response.json({
          threadId: 'deep-link', status: 'idle', lastSeq: 1, summary: null,
          snapshot: { type: 'MESSAGES_SNAPSHOT', messages: [] },
          liveEvents: [], pendingInterrupts: [], pendingAskUser: null, queue: [],
        });
      }
      if (url.endsWith('/runs')) {
        return Response.json({ threadId: 'deep-link', runId: 'r1', status: 'running' }, { status: 202 });
      }
      return defaultBrowserResponse(url);
    }),
  );

  const store = new WorkbenchStore({ draftDebounceMs: 10 });
  await store.connect();
  expect(store.activeThreadId).toBe('deep-link');
  expect(store.composerDraft).toBe('Draft to send');

  await store.sendPrompt('Draft to send');
  expect(env.local.getItem('ara.web.drafts')).toBeNull();
  store.disconnect();
});

it('holds at most one SSE stream per tab, closes it while hidden, and catches up on visibility return without duplicates', async () => {
  const env = createFakeBrowserEnv({ standalone: true, hash: '#/p/proj-a/t/t1' });
  const activeSignals: Array<{ url: string; signal: AbortSignal }> = [];
  const sseUrls: string[] = [];
  let serverSeq = 5;

  const projects = [
    { id: 'proj-a', name: 'A', path: '/a', agent: 'ara', is_scratch: false, is_primary: true, color: 'blue', baseUrl: '' },
    { id: 'scratch', name: 'Scratch', path: '/s', agent: 'py', is_scratch: true, is_primary: false, color: 'amber', baseUrl: '/p/scratch' },
  ];

  vi.stubGlobal(
    'fetch',
    vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input);
      if (url.endsWith('/health')) {
        return Response.json({
          status: 'ok', threadId: 'fresh', model: 'm', contextWindow: 128000,
          permissionMode: 'auto', activeThreads: [], lastSeq: serverSeq,
          hubEnabled: true, primaryProjectId: 'proj-a', projects,
        });
      }
      if (url.includes('/threads/events')) {
        sseUrls.push(url);
        if (init?.signal) activeSignals.push({ url, signal: init.signal });
        // On catch-up after resume, replay seq 6 (which is already in the snapshot) + seq 7 (new).
        if (url.includes('after=5') && serverSeq > 5) {
          const encoder = new TextEncoder();
          const body = new ReadableStream<Uint8Array>({
            start(controller) {
              controller.enqueue(encoder.encode(': connected\n\n'));
              controller.enqueue(encoder.encode(`data: ${JSON.stringify({ type: 'CUSTOM', name: NOTICE_EVENT_NAME, threadId: 't1', seq: 6, value: { text: 'missed-6' } })}\n\n`));
              controller.enqueue(encoder.encode(`data: ${JSON.stringify({ type: 'CUSTOM', name: NOTICE_EVENT_NAME, threadId: 't1', seq: 7, value: { text: 'live-7' } })}\n\n`));
              init?.signal?.addEventListener('abort', () => { try { controller.close(); } catch {} }, { once: true });
            },
          });
          return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
        }
        return makeHangingSseResponse(init?.signal);
      }
      if (url.includes('/threads/t1/snapshot')) {
        return Response.json({
          threadId: 't1', status: 'idle', lastSeq: serverSeq,
          summary: { session_id: 't1', title: 'T1', created_at: '', updated_at: '', message_count: 1 },
          snapshot: { type: 'MESSAGES_SNAPSHOT', messages: [{ id: 'u1', role: 'user', content: 'Hi' }] },
          liveEvents: serverSeq >= 6 ? [{ type: 'CUSTOM', name: NOTICE_EVENT_NAME, threadId: 't1', seq: 6, value: { text: 'missed-6' } }] : [],
          pendingInterrupts: [], pendingAskUser: null, queue: [],
        });
      }
      return defaultBrowserResponse(url);
    }),
  );

  const store = new WorkbenchStore({ initialBackoffMs: 20 });
  await store.connect();
  // Expanding Scratch loads its metadata without opening a second SSE connection.
  await store.connectProject('scratch');
  const openStreams = () => activeSignals.filter((s) => !s.signal.aborted);
  expect(openStreams()).toHaveLength(1);
  expect(openStreams()[0].url).toBe('/threads/events?after=5');

  // Hiding the page closes all SSE streams immediately (0 open while hidden).
  env.setVisibility('hidden');
  expect(openStreams()).toHaveLength(0);

  // Server advances while hidden; returning to visible catches up from after=5 + snapshot without duplicates!
  serverSeq = 6;
  env.setVisibility('visible');
  await vi.waitFor(() => {
    expect(store.items.filter((i) => i.kind === 'notice').map((i) => i.text)).toEqual(['missed-6', 'live-7']);
  });
  expect(openStreams()).toHaveLength(1);
  expect(sseUrls.at(-1)).toBe('/threads/events?after=5');
  store.disconnect();
});

it('tracks offline/reconnecting states, retries unreachable startup on online, and surfaces stalled hydration instead of empty thread', async () => {
  const env = createFakeBrowserEnv({ standalone: true, hash: '#/p/proj-a/t/t-stall', onLine: false });
  let failSnapshot = true;

  vi.stubGlobal(
    'fetch',
    vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input);
      if (url.endsWith('/health')) {
        return Response.json({
          status: 'ok', threadId: 'fresh', model: 'm', contextWindow: 128000,
          permissionMode: 'auto', activeThreads: [], lastSeq: 1,
          hubEnabled: true, primaryProjectId: 'proj-a',
          projects: [{ id: 'proj-a', name: 'A', path: '/a', agent: 'ara', is_scratch: false, is_primary: true, color: 'blue', baseUrl: '' }],
        });
      }
      if (url.includes('/threads/events')) return makeHangingSseResponse(init?.signal);
      if (url.includes('/threads/t-stall/snapshot')) {
        if (failSnapshot) {
          // Simulate HTTP/1.1 connection pool exhaustion hanging until timeout abort.
          return await new Promise<Response>((_, reject) => {
            init?.signal?.addEventListener('abort', () => reject(Object.assign(new Error('Aborted'), { name: 'AbortError' })), { once: true });
          });
        }
        return Response.json({
          threadId: 't-stall', status: 'idle', lastSeq: 1,
          summary: { session_id: 't-stall', title: 'Stalled Thread', created_at: '', updated_at: '', message_count: 1 },
          snapshot: { type: 'MESSAGES_SNAPSHOT', messages: [{ id: 'u1', role: 'user', content: 'Recovered!' }] },
          liveEvents: [], pendingInterrupts: [], pendingAskUser: null, queue: [],
        });
      }
      return defaultBrowserResponse(url);
    }),
  );

  // 1. Launching offline reports offline status immediately.
  const store = new WorkbenchStore({ requestTimeoutMs: 40, initialBackoffMs: 30 });
  const ok = await store.connect();
  expect(ok).toBe(false);
  expect(store.connected).toBe(false);
  expect(store.connectionStatus).toBe('offline');
  expect(store.connectionError).toMatch(/offline/i);

  // 2. Coming online triggers connect; stalled snapshot times out and surfaces error (not connected=true empty welcome).
  env.setOnline(true);
  await vi.waitFor(() => {
    expect(store.connectionError).toMatch(/timed out loading thread/i);
  });
  expect(store.connected).toBe(false);
  expect(store.connectionStatus).toBe('reconnecting');

  // 3. Once the connection frees up, automatic retry hydrates the thread and restores connected=true.
  failSnapshot = false;
  await vi.waitFor(() => {
    expect(store.connected).toBe(true);
    expect(store.connectionStatus).toBe('connected');
    expect(store.items).toContainEqual(expect.objectContaining({ kind: 'user', text: 'Recovered!' }));
  });
  store.disconnect();
});

it('marks disconnected when an SSE stream drops mid-session and reconnects automatically', async () => {
  createFakeBrowserEnv({ standalone: true, hash: '#/p/proj-a/t/t1' });
  let streamAttempt = 0;

  vi.stubGlobal(
    'fetch',
    vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input);
      if (url.endsWith('/health')) {
        return Response.json({
          status: 'ok', threadId: 'fresh', model: 'm', contextWindow: 128000,
          permissionMode: 'auto', activeThreads: [], lastSeq: 1,
          hubEnabled: true, primaryProjectId: 'proj-a',
          projects: [{ id: 'proj-a', name: 'A', path: '/a', agent: 'ara', is_scratch: false, is_primary: true, color: 'blue', baseUrl: '' }],
        });
      }
      if (url.includes('/threads/events')) {
        streamAttempt++;
        if (streamAttempt === 1) {
          // Immediately close stream (EOF) to simulate dropped SSE connection.
          return new Response(': connected\n\n', { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
        }
        return makeHangingSseResponse(init?.signal);
      }
      if (url.includes('/snapshot')) {
        return Response.json({
          threadId: 't1', status: 'idle', lastSeq: 1, summary: null,
          snapshot: { type: 'MESSAGES_SNAPSHOT', messages: [] },
          liveEvents: [], pendingInterrupts: [], pendingAskUser: null, queue: [],
        });
      }
      return defaultBrowserResponse(url);
    }),
  );

  const store = new WorkbenchStore({ initialBackoffMs: 25 });
  await store.connect();
  // First attempt drops -> transitions to disconnected/reconnecting, then second attempt recovers.
  await vi.waitFor(() => {
    expect(streamAttempt).toBeGreaterThanOrEqual(2);
    expect(store.connected).toBe(true);
    expect(store.connectionStatus).toBe('connected');
    expect(store.connectionError).toBeNull();
  });
  store.disconnect();
});

it('keeps the bearer token in sessionStorage only unless "remember on this device" is on', () => {
  const env = createFakeBrowserEnv({ hash: '' });
  const first = new WorkbenchStore();
  first.setAuthToken('secret-1');
  expect(env.session.getItem('ara.web.authToken')).toBe('secret-1');
  expect(env.local.getItem('ara.web.authToken')).toBeNull();

  // A killed PWA loses sessionStorage: without opt-in the token is gone.
  env.session.clear();
  expect(new WorkbenchStore().authToken).toBe('');

  first.setAuthToken('secret-2', true);
  expect(env.local.getItem('ara.web.authToken')).toBe('secret-2');
  env.session.clear();
  const relaunched = new WorkbenchStore();
  expect(relaunched.authToken).toBe('secret-2');
  expect(relaunched.rememberAuthToken).toBe(true);

  // Opting out, or clearing the token, removes the remembered copy.
  relaunched.setAuthToken('secret-2', false);
  expect(env.local.getItem('ara.web.authToken')).toBeNull();
  expect(env.local.getItem('ara.web.rememberAuthToken')).toBeNull();
  relaunched.setAuthToken('', true);
  expect(env.local.getItem('ara.web.authToken')).toBeNull();
});

it('refreshes running / needs-attention status of non-active projects by polling health, without a second stream', async () => {
  createFakeBrowserEnv({ hash: '#/p/proj-a/t/t1' });
  const projects = [
    { id: 'proj-a', name: 'A', path: '/a', agent: 'ara', is_scratch: false, is_primary: true, color: 'blue', baseUrl: '' },
    { id: 'proj-b', name: 'B', path: '/b', agent: 'ara', is_scratch: false, is_primary: false, color: 'green', baseUrl: '/p/proj-b' },
  ];
  let otherStatuses: Record<string, string> = { bg1: 'running' };
  const sseUrls: string[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input);
      if (url.endsWith('/health')) {
        return Response.json({
          status: 'ok', threadId: 'fresh', model: 'm', contextWindow: 128000,
          permissionMode: 'auto', activeThreads: [], lastSeq: 9,
          hubEnabled: true, primaryProjectId: 'proj-a', projects,
          threadStatuses: url.startsWith('/p/proj-b') ? otherStatuses : {},
        });
      }
      if (url.includes('/threads/events')) {
        sseUrls.push(url);
        return makeHangingSseResponse(init?.signal);
      }
      if (url.includes('/snapshot')) {
        return Response.json({
          threadId: 't1', status: 'idle', lastSeq: 9,
          summary: { session_id: 't1', title: 'T1', created_at: '', updated_at: '', message_count: 0 },
          snapshot: { type: 'MESSAGES_SNAPSHOT', messages: [] },
          liveEvents: [], pendingInterrupts: [], pendingAskUser: null, queue: [],
        });
      }
      return defaultBrowserResponse(url);
    }),
  );

  const store = new WorkbenchStore({ initialBackoffMs: 20 });
  await store.connect();
  await store.connectProject('proj-b');
  expect(store.getThreadStatus('proj-b', 'bg1')).toBe('running');

  otherStatuses = { bg1: 'needs_approval' };
  await store.pollBackgroundProjectStatuses();
  expect(store.getThreadStatus('proj-b', 'bg1')).toBe('needs_approval');

  // A thread the server stops reporting has gone idle; its summary (which carries the
  // completion the sidebar's Done status reads) is fetched again.
  const sessionFetches = () =>
    vi.mocked(fetch).mock.calls.filter(([input]) => String(input).startsWith('/p/proj-b/sessions')).length;
  const before = sessionFetches();
  otherStatuses = {};
  await store.pollBackgroundProjectStatuses();
  expect(store.getThreadStatus('proj-b', 'bg1')).toBe('idle');
  await vi.waitFor(() => expect(sessionFetches()).toBeGreaterThan(before));

  // Still exactly one long-lived stream, and it belongs to the active project.
  expect(sseUrls.every((u) => !u.startsWith('/p/proj-b'))).toBe(true);
  store.disconnect();
});

it('pauses and resumes toast auto-dismiss timer cleanly', () => {
  vi.useFakeTimers();
  try {
    createFakeBrowserEnv();
    const store = new WorkbenchStore();
    store.showToast('Reloaded extensions & customizations', 'info');
    expect(store.toast?.text).toBe('Reloaded extensions & customizations');

    vi.advanceTimersByTime(1500);
    store.pauseToastTimer();
    vi.advanceTimersByTime(10_000);
    expect(store.toast?.text).toBe('Reloaded extensions & customizations');

    store.resumeToastTimer();
    vi.advanceTimersByTime(1200);
    expect(store.toast).toBeNull();
    store.disconnect();
  } finally {
    vi.useRealTimers();
  }
});

it('excludes the active thread from drawerActivity while keeping totalRunningCount global', () => {
  createFakeBrowserEnv();
  const store = new WorkbenchStore();
  store.activeProjectId = 'default';
  store.activeThreadId = 't1';
  store.projectSessions = {
    default: [
      {
        session_id: 't1',
        workspace_dir: '/tmp',
        agent_name: 'ara',
        model: 'gpt-5',
        title: 'Active',
        message_count: 2,
        created_at: '2026-12-05T10:00:00Z',
        updated_at: '2026-12-05T10:00:00Z',
      },
      {
        session_id: 't2',
        workspace_dir: '/tmp',
        agent_name: 'ara',
        model: 'gpt-5',
        title: 'Other',
        message_count: 2,
        created_at: '2026-12-05T10:00:00Z',
        updated_at: '2026-12-05T10:00:00Z',
        last_run_status: 'completed',
        last_run_completed_at: '2026-12-05T10:05:00Z',
      },
    ],
  };
  store.threadStatusMap = { 'default:t1': 'running' };

  // Global running count still sees t1 (used by auto-reload guard & document title).
  expect(store.totalRunningCount).toBe(1);
  // Drawer reflects only what is NOT on screen: t1 is excluded, t2 is unread.
  expect(store.drawerActivity).toEqual({ attention: 0, unread: 1, running: 0 });

  // Switching to t2 hides t2 from drawer counts and surfaces t1 as running in the drawer.
  store.activeThreadId = 't2';
  expect(store.drawerActivity).toEqual({ attention: 0, unread: 0, running: 1 });

  // If t1 stops running and has already been seen, the drawer has nothing to flag.
  store.threadStatusMap = { 'default:t1': 'idle' };
  expect(store.drawerActivity).toEqual({ attention: 0, unread: 0, running: 0 });

  store.disconnect();
});

it('mounts and selects a chat agent when browser storage is unavailable', () => {
  createFakeBrowserEnv();
  const inaccessibleStorage = {
    getItem() { throw new Error('Storage unavailable'); },
    setItem() { throw new Error('Storage unavailable'); },
  };
  vi.stubGlobal('localStorage', inaccessibleStorage);
  Object.defineProperty(window, 'localStorage', {
    configurable: true,
    get() { throw new Error('Storage unavailable'); },
  });

  const store = new WorkbenchStore();
  expect(store.chatAgent).toBe('py');
  store.selectChatAgent('notes');
  expect(store.chatAgent).toBe('notes');
  store.disconnect();
});
