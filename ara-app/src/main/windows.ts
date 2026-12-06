import { join } from 'node:path';
import { BrowserWindow } from 'electron';
import type { DeepLinkTarget, OpenWindowInput } from '../shared/ipc';
import { validateServerUrl } from './transport';

export interface ManagedWindow {
  windowId: string;
  win: BrowserWindow;
  startModule: string | null;
  initialRecord: string | null;
  initialDeepLink: DeepLinkTarget | null;
}

export class WindowManager {
  private readonly windows = new Map<number, ManagedWindow>();
  private seq = 0;

  create(options?: {
    moduleId?: string | null;
    recordId?: string | null;
    deepLink?: DeepLinkTarget | null;
    title?: string;
    onClosed?: (webContentsId: number) => void;
  }): ManagedWindow {
    this.seq += 1;
    const windowId = `win-${this.seq}`;
    const win = new BrowserWindow({
      width: 1360,
      height: 860,
      minWidth: 920,
      minHeight: 620,
      title: options?.title || 'Ara Console',
      backgroundColor: '#121212',
      show: true,
      webPreferences: {
        preload: join(__dirname, '../preload/index.js'),
        contextIsolation: true,
        sandbox: true,
        nodeIntegration: false,
        webSecurity: true,
        webviewTag: true,
      },
    });

    const wcId = win.webContents.id;
    const managed: ManagedWindow = {
      windowId,
      win,
      startModule: options?.moduleId ?? options?.deepLink?.moduleId ?? null,
      initialRecord: options?.recordId ?? options?.deepLink?.recordId ?? null,
      initialDeepLink: options?.deepLink ?? null,
    };
    this.windows.set(wcId, managed);

    win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
    win.webContents.on('will-navigate', (event, targetUrl) => {
      const devUrl = process.env.ELECTRON_RENDERER_URL;
      if (devUrl && targetUrl.startsWith(devUrl)) return;
      if (targetUrl.startsWith('file://')) return;
      event.preventDefault();
    });

    // Strict sandbox guard on any embedded McpAppPayload <webview> guest.
    win.webContents.on('will-attach-webview', (event, webPreferences, params) => {
      delete webPreferences.preload;
      webPreferences.nodeIntegration = false;
      webPreferences.contextIsolation = true;
      webPreferences.sandbox = true;
      webPreferences.webSecurity = true;
      try {
        validateServerUrl(params.src || '');
      } catch {
        event.preventDefault();
      }
    });

    const devUrl = process.env.ELECTRON_RENDERER_URL;
    if (devUrl) {
      void win.loadURL(devUrl);
    } else {
      void win.loadFile(join(__dirname, '../renderer/index.html'));
    }

    win.on('closed', () => {
      this.windows.delete(wcId);
      options?.onClosed?.(wcId);
    });
    return managed;
  }

  openTearOut(input?: OpenWindowInput, onClosed?: (webContentsId: number) => void): ManagedWindow {
    return this.create({
      moduleId: input?.moduleId ?? null,
      recordId: input?.recordId ?? null,
      title: input?.title || (input?.moduleId ? `Ara Console — ${input.moduleId}` : 'Ara Console'),
      onClosed,
    });
  }

  getBySender(webContentsId: number): ManagedWindow | undefined {
    return this.windows.get(webContentsId);
  }

  isTrustedSender(senderFrame: Electron.WebFrameMain | null): boolean {
    if (!senderFrame) return false;
    for (const entry of this.windows.values()) {
      if (!entry.win.isDestroyed() && entry.win.webContents.mainFrame === senderFrame) {
        return true;
      }
    }
    return false;
  }

  list(): ManagedWindow[] {
    return [...this.windows.values()].filter((w) => !w.win.isDestroyed());
  }

  sendTo(webContentsId: number, channel: string, payload: unknown): void {
    const entry = this.windows.get(webContentsId);
    if (!entry || entry.win.isDestroyed()) return;
    entry.win.webContents.send(channel, payload);
  }

  broadcast(channel: string, payload: unknown): void {
    for (const entry of this.list()) {
      entry.win.webContents.send(channel, payload);
    }
  }

  dispatchDeepLink(target: DeepLinkTarget): void {
    const focused = BrowserWindow.getFocusedWindow();
    const targetWin =
      (focused && !focused.isDestroyed() ? focused : this.list()[0]?.win) ?? null;
    if (targetWin) {
      if (targetWin.isMinimized()) targetWin.restore();
      targetWin.focus();
      targetWin.webContents.send('ara:deep-link', target);
    } else {
      this.create({ deepLink: target });
    }
  }
}
