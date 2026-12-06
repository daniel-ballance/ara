import { afterEach, beforeEach, vi } from 'vitest';
import type { AGUIEvent } from '../types';
import { preloadCanvasRuntime } from './canvasRuntimeHandle';
import { WorkbenchStore } from './workbench.svelte';

// Store tests drive Canvas co-driving with fake timers, so start from a warm (already fetched) lazy
// Canvas runtime chunk; the cold path is covered in `workbench.canvasSync.test.ts`.
await preloadCanvasRuntime();

function stream(events: object[]) {
  return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''));
}

function createMemoryStorage(): Storage {
  const data = new Map<string, string>();
  return {
    get length() {
      return data.size;
    },
    clear() {
      data.clear();
    },
    getItem(key: string) {
      return data.get(key) ?? null;
    },
    key(index: number) {
      return [...data.keys()][index] ?? null;
    },
    removeItem(key: string) {
      data.delete(key);
    },
    setItem(key: string, value: string) {
      data.set(key, String(value));
    },
  };
}

export function createFakeBrowserEnv(opts?: { standalone?: boolean; hash?: string; onLine?: boolean; visible?: boolean }) {
  const local = createMemoryStorage();
  const session = createMemoryStorage();
  const windowTarget = new EventTarget();
  const docTarget = new EventTarget();
  let hash = opts?.hash ?? '';
  let onLine = opts?.onLine ?? true;
  let visibilityState: DocumentVisibilityState = opts?.visible === false ? 'hidden' : 'visible';

  const fakeWindow = {
    location: {
      get hash() {
        return hash;
      },
      set hash(v: string) {
        hash = v;
      },
    },
    history: {
      replaceState(_s: unknown, _t: string, url: string) {
        hash = url.startsWith('#') ? url : '';
      },
    },
    navigator: {
      get onLine() {
        return onLine;
      },
      standalone: Boolean(opts?.standalone),
    },
    matchMedia(query: string) {
      return {
        matches: query === '(display-mode: standalone)' ? Boolean(opts?.standalone) : false,
        media: query,
        addEventListener() {},
        removeEventListener() {},
      };
    },
    addEventListener: windowTarget.addEventListener.bind(windowTarget),
    removeEventListener: windowTarget.removeEventListener.bind(windowTarget),
    dispatchEvent: windowTarget.dispatchEvent.bind(windowTarget),
    setTimeout,
    clearTimeout,
  };

  const fakeDocument = {
    get visibilityState() {
      return visibilityState;
    },
    title: '',
    documentElement: {
      setAttribute() {},
      removeAttribute() {},
      style: { removeProperty() {} },
    },
    querySelector() {
      return null;
    },
    querySelectorAll() {
      return [];
    },
    addEventListener: docTarget.addEventListener.bind(docTarget),
    removeEventListener: docTarget.removeEventListener.bind(docTarget),
    dispatchEvent: docTarget.dispatchEvent.bind(docTarget),
  };

  vi.stubGlobal('localStorage', local);
  vi.stubGlobal('sessionStorage', session);
  vi.stubGlobal('window', fakeWindow);
  vi.stubGlobal('document', fakeDocument);
  vi.stubGlobal('navigator', fakeWindow.navigator);

  return {
    local,
    session,
    setOnline(next: boolean) {
      onLine = next;
      windowTarget.dispatchEvent(new Event(next ? 'online' : 'offline'));
    },
    setVisibility(next: DocumentVisibilityState) {
      visibilityState = next;
      docTarget.dispatchEvent(new Event('visibilitychange'));
    },
    dispatchPageShow(persisted = true) {
      const ev = new Event('pageshow') as PageTransitionEvent;
      Object.defineProperty(ev, 'persisted', { value: persisted });
      windowTarget.dispatchEvent(ev);
    },
    getHash() {
      return hash;
    },
  };
}

export function makeHangingSseResponse(signal?: AbortSignal | null) {
  let closed = false;
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(encoder.encode(': connected\n\n'));
      signal?.addEventListener(
        'abort',
        () => {
          if (!closed) {
            closed = true;
            try {
              controller.close();
            } catch {
              // ignore
            }
          }
        },
        { once: true },
      );
    },
  });
  return new Response(body, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream' },
  });
}

export function defaultBrowserResponse(url: string): Response {
  if (url.includes('/sessions')) return Response.json({ sessions: [] });
  if (url.includes('/files')) return Response.json({ files: [] });
  if (url.includes('/customizations')) return Response.json({ revision: '1', themes: [], styles: [], scripts: [], untrusted: [] });
  return Response.json({});
}

export function fakeServer() {
  let workbench: WorkbenchStore;
  const fetchMock = vi.fn<typeof fetch>();
  const server = {
    proposed: '',
    start: (): Response | Promise<Response> => Response.json({ status: 'running' }, { status: 202 }),
    snapshot: (): Response => Response.json({ activeRunId: null }),
    paths: [] as string[],
  };
  let journal: ReadableStreamDefaultController<Uint8Array> | undefined;
  let journalEnabled = false;

  function journalResponse(signal?: AbortSignal | null): Response {
    return new Response(new ReadableStream<Uint8Array>({
      start(controller) {
        journal = controller;
        signal?.addEventListener('abort', () => {
          if (journal === controller) journal = undefined;
          controller.close();
        }, { once: true });
      },
    }), { headers: { 'Content-Type': 'text/event-stream' } });
  }

  function publish(event: AGUIEvent) {
    if (!journal) throw new Error('Expected an open project journal');
    journal.enqueue(new TextEncoder().encode('data: ' + JSON.stringify(event) + '\n\n'));
  }

  beforeEach(() => {
    server.paths = [];
    server.proposed = '';
    journalEnabled = false;
    journal = undefined;
    workbench = new WorkbenchStore();
    server.snapshot = () => Response.json({ activeRunId: null });
    fetchMock.mockImplementation(async (input, init) => {
      const path = String(input);
      server.paths.push(path);
      if (path.endsWith('/health')) return Response.json({ status: 'ok', threadId: workbench.activeThreadId });
      if (path.includes('/threads/events')) {
        return journalEnabled ? journalResponse(init?.signal) : new Response(null, { status: 401 });
      }
      if (path.endsWith('/runs')) {
        server.proposed = JSON.parse(String(fetchMock.mock.calls.at(-1)?.[1]?.body)).runId;
        return server.start();
      }
      if (path.endsWith('/snapshot')) return server.snapshot();
      if (path === '/ag-ui') return stream([
        { type: 'RUN_STARTED', runId: server.proposed },
        { type: 'TEXT_MESSAGE_CONTENT', delta: 'legacy reply' },
        { type: 'RUN_FINISHED', runId: server.proposed },
      ]);
      return Response.json({ sessions: [] });
    });
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    workbench.disconnect();
    vi.unstubAllGlobals();
    fetchMock.mockReset();
  });

  return {
    get workbench() { return workbench; },
    server,
    fetchMock,
    enableJournal: () => { journalEnabled = true; },
    publish,
  };
}
