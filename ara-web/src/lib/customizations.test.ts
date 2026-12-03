import { afterEach, describe, expect, it, vi } from 'vitest';
import { UnauthorizedError } from './agui';
import { CustomizationManager } from './customizations.svelte';
import { ThreadStore } from './stores/thread.svelte';
import { WorkbenchStore } from './stores/workbench.svelte';

async function loadDataEsm(code: string): Promise<Record<string, unknown>> {
  return (await import(
    /* @vite-ignore */ `data:text/javascript;charset=utf-8,${encodeURIComponent(code)}`
  )) as Record<string, unknown>;
}

describe('CustomizationManager (real ESM scripts, project-switch disposal, 401)', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('executes real non-empty ESM script, enforces protected button, and disposes on project switch', async () => {
    const eventsSeen: string[] = [];
    let disposedCount = 0;
    const toasts: string[] = [];

    (globalThis as Record<string, unknown>).__araTestHook = {
      onEvent: (name: string) => eventsSeen.push(name),
      onDispose: () => {
        disposedCount++;
      },
    };

    const scriptCode = `
      export function activate(api) {
        api.registerComponent('sparkline', (el, comp) => {
          el.textContent = 'spark:' + JSON.stringify(comp.values || []);
        });
        api.registerComponent('button', () => {});
        api.registerCommand('/hello', {
          description: 'Say hi',
          run: (arg) => api.toast('hi:' + arg),
        });
        api.onEvent((ev) => globalThis.__araTestHook.onEvent(String(ev.name || ev.type)));
        return () => globalThis.__araTestHook.onDispose();
      }
    `;

    const fetchMock = vi.fn<typeof fetch>(async (input) => {
      const url = String(input);
      if (url === '/p/a/customizations') {
        return Response.json({
          revision: 'rev-a1',
          themes: [
            {
              id: 'nord',
              label: 'Nord',
              dark: true,
              source: 'workspace',
              seeds: { '--canvas': '#2e3440' },
              css: "@layer presets { :root[data-preset='nord'] { --canvas: #2e3440; } }",
            },
          ],
          styles: [{ id: 's-1', name: 'extra', source: 'workspace', url: '/ext/s-1' }],
          scripts: [{ id: 'j-1', name: 'widget', source: 'workspace', url: '/ext/j-1' }],
          untrusted: [],
        });
      }
      if (url === '/p/a/ext/s-1') return new Response('.foo { color: red; }');
      if (url === '/p/a/ext/j-1') return new Response(scriptCode);
      if (url === '/p/b/customizations') {
        return Response.json({ revision: 'rev-b1', themes: [], styles: [], scripts: [], untrusted: [] });
      }
      return new Response('not found', { status: 404 });
    });
    vi.stubGlobal('fetch', fetchMock);

    const mgr = new CustomizationManager({
      runCommand: async () => {},
      sendPrompt: async () => {},
      toast: (text) => toasts.push(text),
      loadModule: loadDataEsm,
    });

    await mgr.loadForProject('proj-a', { baseUrl: '/p/a', token: 'tok' });

    // Real ESM script actually executed!
    expect(mgr.getRenderer('sparkline')).toBeTypeOf('function');
    // Protected `button` override was rejected!
    expect(mgr.getRenderer('button')).toBeUndefined();
    expect(mgr.errors.some((e) => e.source === 'registerComponent')).toBe(true);
    // Registered command preserves argument casing!
    const cmd = mgr.getCommand('/hello');
    expect(cmd).toBeDefined();
    await cmd!.run('KeepCase');
    expect(toasts).toEqual(['hi:KeepCase']);
    // Event listener is strictly scoped to owning project `proj-a`!
    mgr.dispatchEvent('proj-b', { type: 'CUSTOM', name: 'wrong-proj' });
    mgr.dispatchEvent('proj-a', { type: 'CUSTOM', name: 'right-proj' });
    expect(eventsSeen).toEqual(['right-proj']);
    expect(mgr.themes.map((t) => t.id)).toEqual(['nord']);

    // Project switch immediately disposes `proj-a` assets and runs disposer!
    await mgr.loadForProject('proj-b', { baseUrl: '/p/b', token: 'tok' });
    expect(disposedCount).toBe(1);
    expect(mgr.getRenderer('sparkline')).toBeUndefined();
    expect(mgr.getCommand('/hello')).toBeUndefined();
    expect(mgr.themes).toEqual([]);

    mgr.dispose();
    delete (globalThis as Record<string, unknown>).__araTestHook;
  });

  it('cancels stale async activate() on rapid project switch and propagates 401', async () => {
    let releaseSlow!: () => void;
    let lateDisposed = false;
    (globalThis as Record<string, unknown>).__araSlowHook = {
      wait: () => new Promise<void>((r) => { releaseSlow = r; }),
      onDispose: () => { lateDisposed = true; },
    };

    const slowScript = `
      export async function activate(api) {
        await globalThis.__araSlowHook.wait();
        api.registerComponent('stale', () => {});
        return () => globalThis.__araSlowHook.onDispose();
      }
    `;

    const fetchMock = vi.fn<typeof fetch>(async (input) => {
      const url = String(input);
      if (url === '/p/slow/customizations') {
        return Response.json({
          revision: 'r1',
          themes: [],
          styles: [],
          scripts: [{ id: 'j-slow', name: 'slow', source: 'workspace', url: '/ext/j-slow' }],
          untrusted: [],
        });
      }
      if (url === '/p/slow/ext/j-slow') return new Response(slowScript);
      if (url === '/p/fast/customizations') {
        return Response.json({ revision: 'r2', themes: [], styles: [], scripts: [], untrusted: [] });
      }
      if (url === '/p/auth/customizations') {
        return new Response('unauthorized', { status: 401 });
      }
      return new Response('not found', { status: 404 });
    });
    vi.stubGlobal('fetch', fetchMock);

    let authTriggered = false;
    const mgr = new CustomizationManager({
      runCommand: async () => {},
      sendPrompt: async () => {},
      toast: () => {},
      onAuthRequired: () => { authTriggered = true; },
      loadModule: loadDataEsm,
    });

    const slowLoad = mgr.loadForProject('slow', { baseUrl: '/p/slow', token: 't' });
    // Wait a tick for slow `activate()` to suspend.
    await new Promise((r) => setTimeout(r, 20));
    // Switch to `fast` BEFORE `slow` finishes activating!
    await mgr.loadForProject('fast', { baseUrl: '/p/fast', token: 't' });
    releaseSlow();
    await slowLoad;

    // Stale component was NOT registered, and its late disposer ran immediately!
    expect(mgr.getRenderer('stale')).toBeUndefined();
    expect(lateDisposed).toBe(true);

    // 401 propagates UnauthorizedError and sets authRequired callback!
    await expect(mgr.loadForProject('auth', { baseUrl: '/p/auth', token: null })).rejects.toBeInstanceOf(
      UnauthorizedError,
    );
    expect(authTriggered).toBe(true);

    mgr.dispose();
    delete (globalThis as Record<string, unknown>).__araSlowHook;
  });
});

describe('Idle ask_user status & global journal broadcasts', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('restores idle thread to idle (not wedged running) after ara.ask_user_resolved', () => {
    const thread = new ThreadStore('default', 't-idle');
    expect(thread.activeRunId).toBeNull();
    expect(thread.isRunning).toBe(false);

    thread.applyEvent({
      type: 'CUSTOM',
      name: 'ara.ask_user',
      value: {
        request_id: 'req-idle-1',
        questions: [{ header: 'Q', question: 'Ok?', options: [{ label: 'Yes' }] }],
      },
    });
    expect(thread.status).toBe('needs_answer');
    expect(thread.isRunning).toBe(false);

    thread.applyEvent({
      type: 'CUSTOM',
      name: 'ara.ask_user_resolved',
      value: { request_id: 'req-idle-1' },
    });
    expect(thread.pendingAskUser).toBeNull();
    expect(thread.status).toBe('idle');
    expect(thread.isRunning).toBe(false);
  });

  it('handles global ara.status and ara.plugins.reloaded broadcasts with empty threadId', async () => {
    const fetchMock = vi.fn<typeof fetch>(async (input) => {
      const url = String(input);
      if (url.endsWith('/customizations')) {
        return Response.json({ revision: 'r1', themes: [], styles: [], scripts: [], untrusted: [] });
      }
      return Response.json({
        status: 'ok',
        threadId: 't1',
        model: 'test',
        contextWindow: null,
        permissionMode: 'auto',
        plugins: [{ name: 'ara', commands: ['/plugins'] }],
        commands: [{ name: '/plugins', description: 'Plugins', source: 'ara' }],
        statusChips: [{ id: 'c1', label: 'ok', tone: 'success' }],
      });
    });
    vi.stubGlobal('fetch', fetchMock);

    const wb = new WorkbenchStore();
    wb.projectHealth = {
      default: {
        status: 'ok',
        threadId: 't1',
        model: 'test',
        contextWindow: null,
        permissionMode: 'auto',
        plugins: [],
        commands: [],
        statusChips: [],
      },
    };
    const receiver = wb as unknown as {
      handleProjectEvent(project: string, event: Record<string, unknown>): void;
    };

    // Global `ara.status` with empty `threadId` updates statusChips!
    receiver.handleProjectEvent('default', {
      type: 'ACTIVITY_SNAPSHOT',
      threadId: '',
      messageId: 'ara-status-chips',
      activityType: 'ara.status',
      content: { chips: [{ id: 'mcp', label: 'mcp:2', tone: 'info' }] },
      replace: true,
    });
    expect(wb.statusChips).toEqual([{ id: 'mcp', label: 'mcp:2', tone: 'info' }]);

    // Global `ara.plugins.reloaded` with empty `threadId` updates plugins & pluginErrors!
    receiver.handleProjectEvent('default', {
      type: 'CUSTOM',
      threadId: '',
      name: 'ara.plugins.reloaded',
      value: {
        loaded: ['ara', 'checks'],
        plugins: [{ name: 'ara' }, { name: 'checks' }],
        errors: [{ source: 'bad.py', error: 'SyntaxError' }],
        untrusted_workspace: true,
        untrusted_items: ['.ara/plugins/x.py'],
      },
    });
    expect(wb.plugins.map((p) => p.name)).toEqual(['ara', 'checks']);
    expect(wb.pluginErrors).toEqual([{ source: 'bad.py', error: 'SyntaxError' }]);
    expect(wb.untrustedItems).toEqual(['.ara/plugins/x.py']);

    // Duplicate `ara.notice` with identical `id` from POST SSE + journal SSE deduplicates cleanly!
    wb.activeThread.applyEvent({
      type: 'CUSTOM',
      name: 'ara.notice',
      value: { id: 'notice-dup-1', text: 'Bumped 1', level: 'info' },
    });
    wb.activeThread.applyEvent({
      type: 'CUSTOM',
      name: 'ara.notice',
      value: { id: 'notice-dup-1', text: 'Bumped 1', level: 'info' },
    });
    const matchedNotices = wb.activeThread.items.filter(
      (it) => it.kind === 'notice' && it.id === 'notice-dup-1',
    );
    expect(matchedNotices).toHaveLength(1);

    wb.disconnect();
  });

  it('caches dual-mode custom theme modes and light-dark seeds and switches light/dark/system cleanly', async () => {
    const attrs = new Map<string, string>();
    const styles = new Map<string, string>();
    const metaAttrs = new Map<string, string>([['content', 'light dark']]);
    const storage = new Map<string, string>();

    vi.stubGlobal('localStorage', {
      getItem: (k: string) => storage.get(k) ?? null,
      setItem: (k: string, v: string) => {
        storage.set(k, v);
      },
      removeItem: (k: string) => {
        storage.delete(k);
      },
    });
    vi.stubGlobal('document', {
      documentElement: {
        setAttribute: (k: string, v: string) => attrs.set(k, v),
        removeAttribute: (k: string) => attrs.delete(k),
        style: {
          removeProperty: (k: string) => styles.delete(k),
          setProperty: (k: string, v: string) => styles.set(k, v),
        },
      },
      head: {
        appendChild: () => {},
      },
      createElement: () => ({
        setAttribute: () => {},
        remove: () => {},
        textContent: '',
      }),
      querySelector: (sel: string) =>
        sel === 'meta[name="color-scheme"]'
          ? {
              setAttribute: (k: string, v: string) => metaAttrs.set(k, v),
            }
          : null,
    });

    const fetchMock = vi.fn<typeof fetch>(async (input) => {
      if (String(input).endsWith('/customizations')) {
        return Response.json({
          revision: 'rev-dual-1',
          themes: [
            {
              id: 'atom-one',
              label: 'Atom One',
              dark: true,
              modes: ['light', 'dark'],
              source: 'workspace',
              seeds: { '--canvas': 'light-dark(#fafafa, #282c34)' },
              css: "@layer presets { :root[data-preset='atom-one'], [data-preset='atom-one'] { --canvas: light-dark(#fafafa, #282c34); } }",
            },
          ],
          styles: [],
          scripts: [],
          untrusted: [],
        });
      }
      return new Response('not found', { status: 404 });
    });
    vi.stubGlobal('fetch', fetchMock);

    const wb = new WorkbenchStore();
    await wb.customizations.loadForProject('default', { baseUrl: '', token: null });
    wb.setPreset('atom-one');
    expect(attrs.get('data-preset')).toBe('atom-one');
    const cached = JSON.parse(storage.get('ara.web.customThemeSeeds') ?? '{}');
    expect(cached.id).toBe('atom-one');
    expect(cached.modes).toEqual(['light', 'dark']);
    expect(cached.seeds['--canvas']).toBe('light-dark(#fafafa, #282c34)');

    wb.setTheme('light');
    expect(attrs.get('data-theme')).toBe('light');
    expect(metaAttrs.get('content')).toBe('light');

    wb.setTheme('dark');
    expect(attrs.get('data-theme')).toBe('dark');
    expect(metaAttrs.get('content')).toBe('dark');

    wb.setTheme('system');
    expect(attrs.has('data-theme')).toBe(false);
    expect(metaAttrs.get('content')).toBe('light dark');

    wb.disconnect();
  });
});
