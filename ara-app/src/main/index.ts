import { join } from 'node:path';
import { app, BrowserWindow, ipcMain, safeStorage, session } from 'electron';
import type {
  AraConnectionInput,
  AraRequestInput,
  AraStreamEvent,
} from '../shared/ipc';
import { CredentialVault } from './credentials';
import { AraMainTransport, validateServerUrl } from './transport';

const DEFAULT_SERVER_URL = 'http://127.0.0.1:8000';

let mainWindow: BrowserWindow | null = null;
const activeStreams = new Map<string, () => void>();

function isTrustedSender(senderFrame: Electron.WebFrameMain | null): boolean {
  return Boolean(mainWindow && senderFrame && senderFrame === mainWindow.webContents.mainFrame);
}

function configureCsp(isDev: boolean): void {
  const csp = isDev
    ? "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self' ws://localhost:* http://localhost:*; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    : "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'";

  session.defaultSession.webRequest.onHeadersReceived((details, callback) => {
    callback({
      responseHeaders: {
        ...details.responseHeaders,
        'Content-Security-Policy': [csp],
      },
    });
  });
}

function closeAllStreams(): void {
  for (const stop of activeStreams.values()) {
    try {
      stop();
    } catch {
      // ignore stream cleanup errors during shutdown
    }
  }
  activeStreams.clear();
}

function sendStreamEvent(payload: AraStreamEvent): void {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  mainWindow.webContents.send('ara:stream-event', payload);
}

function createWindow(): BrowserWindow {
  const win = new BrowserWindow({
    width: 1360,
    height: 860,
    minWidth: 920,
    minHeight: 620,
    title: 'Ara Console',
    backgroundColor: '#121212',
    show: true,
    webPreferences: {
      preload: join(__dirname, '../preload/index.js'),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      webSecurity: true,
      webviewTag: false,
    },
  });

  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  win.webContents.on('will-navigate', (event, targetUrl) => {
    const devUrl = process.env.ELECTRON_RENDERER_URL;
    if (devUrl && targetUrl.startsWith(devUrl)) return;
    if (targetUrl.startsWith('file://')) return;
    event.preventDefault();
  });

  const devUrl = process.env.ELECTRON_RENDERER_URL;
  if (devUrl) {
    void win.loadURL(devUrl);
  } else {
    void win.loadFile(join(__dirname, '../renderer/index.html'));
  }

  win.on('closed', () => {
    closeAllStreams();
    mainWindow = null;
  });
  return win;
}

app.whenReady().then(() => {
  const isDev = Boolean(process.env.ELECTRON_RENDERER_URL);
  configureCsp(isDev);

  const storagePath = join(app.getPath('userData'), 'connection.json');
  const vault = new CredentialVault({
    defaultServerUrl: DEFAULT_SERVER_URL,
    storagePath,
    safeStorage,
  });

  const envUrl = process.env.ARA_APP_SERVER_URL?.trim();
  const envToken = process.env.ARA_APP_SERVER_TOKEN?.trim();
  const startModule = process.env.ARA_APP_START_MODULE?.trim() || null;
  if (envUrl || envToken) {
    const safeUrl = envUrl ? validateServerUrl(envUrl) : undefined;
    vault.applySessionOverride({
      serverUrl: safeUrl,
      token: envToken ?? undefined,
    });
  }

  const transport = new AraMainTransport(vault);

  ipcMain.handle('ara:status', (event) => {
    if (!isTrustedSender(event.senderFrame)) {
      throw new Error('Unauthorized IPC sender.');
    }
    return vault.getPublicStatus(startModule);
  });

  ipcMain.handle('ara:connect', (event, input: AraConnectionInput) => {
    if (!isTrustedSender(event.senderFrame)) {
      throw new Error('Unauthorized IPC sender.');
    }
    const safeUrl = validateServerUrl(input.serverUrl);
    vault.updateConnection({
      serverUrl: safeUrl,
      token: input.token,
      clearToken: input.clearToken,
    });
    return vault.getPublicStatus(startModule);
  });

  ipcMain.handle('ara:request', (event, input: AraRequestInput) => {
    if (!isTrustedSender(event.senderFrame)) {
      throw new Error('Unauthorized IPC sender.');
    }
    return transport.request(input);
  });

  ipcMain.handle('ara:subscribe', (event, streamId: string, path: string) => {
    if (!isTrustedSender(event.senderFrame)) {
      throw new Error('Unauthorized IPC sender.');
    }
    activeStreams.get(streamId)?.();
    const stop = transport.openSseStream({
      method: 'GET',
      path,
      onOpen: () => sendStreamEvent({ streamId, kind: 'open' }),
      onEvent: (data) => sendStreamEvent({ streamId, kind: 'event', data }),
      onError: (error) => {
        activeStreams.delete(streamId);
        sendStreamEvent({ streamId, kind: 'error', error });
      },
      onDone: () => {
        activeStreams.delete(streamId);
        sendStreamEvent({ streamId, kind: 'done' });
      },
    });
    activeStreams.set(streamId, stop);
    return { ok: true };
  });

  ipcMain.handle('ara:stream-chat', (event, streamId: string, body: Record<string, unknown>) => {
    if (!isTrustedSender(event.senderFrame)) {
      throw new Error('Unauthorized IPC sender.');
    }
    activeStreams.get(streamId)?.();
    const stop = transport.openSseStream({
      method: 'POST',
      path: '/ag-ui',
      body,
      onOpen: () => sendStreamEvent({ streamId, kind: 'open' }),
      onEvent: (data) => sendStreamEvent({ streamId, kind: 'event', data }),
      onError: (error) => {
        activeStreams.delete(streamId);
        sendStreamEvent({ streamId, kind: 'error', error });
      },
      onDone: () => {
        activeStreams.delete(streamId);
        sendStreamEvent({ streamId, kind: 'done' });
      },
    });
    activeStreams.set(streamId, stop);
    return { ok: true };
  });

  ipcMain.handle('ara:unsubscribe', (event, streamId: string) => {
    if (!isTrustedSender(event.senderFrame)) {
      throw new Error('Unauthorized IPC sender.');
    }
    const stop = activeStreams.get(streamId);
    if (stop) {
      activeStreams.delete(streamId);
      stop();
    }
    return { ok: true };
  });

  mainWindow = createWindow();

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      mainWindow = createWindow();
    }
  });
});

app.on('window-all-closed', () => {
  closeAllStreams();
  if (process.platform !== 'darwin') {
    app.quit();
  }
});
