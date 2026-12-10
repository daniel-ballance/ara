import { beforeEach, describe, expect, it, vi } from 'vitest';

const createdOptions: Array<Record<string, unknown>> = [];
const windowHandlers = new Map<string, (...args: unknown[]) => unknown>();
let windowOpenHandler: ((details: { url: string }) => { action: string }) | null = null;
let nextId = 1;

vi.mock('electron', () => {
  class FakeBrowserWindow {
    static getFocusedWindow = vi.fn(() => null);
    webContents: {
      id: number;
      mainFrame: Record<string, unknown>;
      setWindowOpenHandler: (fn: (details: { url: string }) => { action: string }) => void;
      on: (event: string, fn: (...args: unknown[]) => unknown) => void;
      send: ReturnType<typeof vi.fn>;
    };
    private destroyed = false;

    constructor(opts: Record<string, unknown>) {
      createdOptions.push(opts);
      this.webContents = {
        id: nextId++,
        mainFrame: {},
        setWindowOpenHandler: (fn) => {
          windowOpenHandler = fn;
        },
        on: (event, fn) => {
          windowHandlers.set(event, fn);
        },
        send: vi.fn(),
      };
    }

    loadURL = vi.fn(() => Promise.resolve());
    loadFile = vi.fn(() => Promise.resolve());
    on = vi.fn();
    focus = vi.fn();
    restore = vi.fn();
    isMinimized = vi.fn(() => false);
    isDestroyed = () => this.destroyed;
  }

  return { BrowserWindow: FakeBrowserWindow };
});

import { WindowManager } from '../src/main/windows';

describe('WindowManager security invariants', () => {
  beforeEach(() => {
    createdOptions.length = 0;
    windowHandlers.clear();
    windowOpenHandler = null;
  });

  it('enforces contextIsolation, sandbox, webSecurity, and disables nodeIntegration', () => {
    const manager = new WindowManager();
    manager.create();

    expect(createdOptions).toHaveLength(1);
    const prefs = createdOptions[0].webPreferences as Record<string, unknown>;
    expect(prefs.contextIsolation).toBe(true);
    expect(prefs.sandbox).toBe(true);
    expect(prefs.nodeIntegration).toBe(false);
    expect(prefs.webSecurity).toBe(true);
  });

  it('denies popups and blocks arbitrary external navigation', () => {
    const manager = new WindowManager();
    manager.create();

    expect(windowOpenHandler).not.toBeNull();
    expect(windowOpenHandler!({ url: 'https://evil.example/' })).toEqual({ action: 'deny' });

    const willNavigate = windowHandlers.get('will-navigate');
    expect(willNavigate).toBeDefined();

    const blockedEvent = { preventDefault: vi.fn() };
    willNavigate!(blockedEvent, 'https://evil.example/phish');
    expect(blockedEvent.preventDefault).toHaveBeenCalledOnce();

    const fileEvent = { preventDefault: vi.fn() };
    willNavigate!(fileEvent, 'file:///app/index.html');
    expect(fileEvent.preventDefault).not.toHaveBeenCalled();
  });

  it('strips preload, forces sandbox, and rejects non-validated webview URLs', () => {
    const manager = new WindowManager();
    manager.create();

    const willAttach = windowHandlers.get('will-attach-webview');
    expect(willAttach).toBeDefined();

    const badEvent = { preventDefault: vi.fn() };
    const prefs: Record<string, unknown> = {
      preload: '/attacker/preload.js',
      nodeIntegration: true,
      contextIsolation: false,
      sandbox: false,
      webSecurity: false,
    };
    willAttach!(badEvent, prefs, { src: 'javascript:alert(1)' });

    expect(prefs.preload).toBeUndefined();
    expect(prefs.nodeIntegration).toBe(false);
    expect(prefs.contextIsolation).toBe(true);
    expect(prefs.sandbox).toBe(true);
    expect(prefs.webSecurity).toBe(true);
    expect(badEvent.preventDefault).toHaveBeenCalledOnce();

    const okEvent = { preventDefault: vi.fn() };
    willAttach!(okEvent, { ...prefs }, { src: 'http://127.0.0.1:8000/embed' });
    expect(okEvent.preventDefault).not.toHaveBeenCalled();
  });
});
