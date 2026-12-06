import { join } from 'node:path';
import { app, ipcMain, safeStorage, session } from 'electron';
import type {
  AraConnectionInput,
  AraRequestInput,
  AraStreamEvent,
  DeepLinkTarget,
  McpServerScope,
  McpServerUpsert,
  OpenWindowInput,
} from '../shared/ipc';
import { CredentialVault } from './credentials';
import { extractDeepLinkFromArgv, parseAraDeepLink } from './deeplink';
import { AraMainTransport, pinCoDriverView, validateServerUrl } from './transport';
import { WindowManager } from './windows';
import { McpConnections } from './mcpConnections';

const DEFAULT_SERVER_URL = 'http://127.0.0.1:8000';

const windows = new WindowManager();
const streamsByOwner = new Map<number, Map<string, () => void>>();
let pendingDeepLink: DeepLinkTarget | null = null;

function configureCsp(isDev: boolean): void {
  const csp = isDev
    ? "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; media-src 'self' data:; connect-src 'self' ws://localhost:* http://localhost:*; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    : "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; media-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'";

  session.defaultSession.webRequest.onHeadersReceived((details, callback) => {
    callback({
      responseHeaders: {
        ...details.responseHeaders,
        'Content-Security-Policy': [csp],
      },
    });
  });
}

function closeOwnerStreams(ownerId: number): void {
  const map = streamsByOwner.get(ownerId);
  if (!map) return;
  for (const stop of map.values()) {
    try {
      stop();
    } catch {
      // ignore stream cleanup errors
    }
  }
  map.clear();
  streamsByOwner.delete(ownerId);
}

function closeAllStreams(): void {
  for (const ownerId of streamsByOwner.keys()) {
    closeOwnerStreams(ownerId);
  }
}

function registerStream(ownerId: number, streamId: string, stop: () => void): void {
  let map = streamsByOwner.get(ownerId);
  if (!map) {
    map = new Map();
    streamsByOwner.set(ownerId, map);
  }
  map.get(streamId)?.();
  map.set(streamId, stop);
}

function removeStream(ownerId: number, streamId: string): void {
  const map = streamsByOwner.get(ownerId);
  if (!map) return;
  const stop = map.get(streamId);
  if (stop) {
    map.delete(streamId);
    stop();
  }
}

function sendStreamEvent(ownerId: number, payload: AraStreamEvent): void {
  windows.sendTo(ownerId, 'ara:stream-event', payload);
}

// Register `ara://` protocol client (best-effort across dev/packaged environments).
try {
  app.setAsDefaultProtocolClient('ara');
} catch {
  // ignore in non-packaged or restricted environments
}

app.on('open-url', (event, rawUrl) => {
  event.preventDefault();
  const target = parseAraDeepLink(rawUrl);
  if (!target) return;
  if (app.isReady()) {
    windows.dispatchDeepLink(target);
  } else {
    pendingDeepLink = target;
  }
});

app.on('second-instance', (_event, argv) => {
  const target = extractDeepLinkFromArgv(argv);
  if (target) {
    windows.dispatchDeepLink(target);
  } else {
    const first = windows.list()[0];
    if (first) {
      if (first.win.isMinimized()) first.win.restore();
      first.win.focus();
    }
  }
});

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
  const envDeepLink = process.env.ARA_APP_DEEP_LINK?.trim()
    ? parseAraDeepLink(process.env.ARA_APP_DEEP_LINK.trim())
    : null;
  const argvDeepLink = extractDeepLinkFromArgv(process.argv);
  const initialDeepLink = pendingDeepLink ?? envDeepLink ?? argvDeepLink;
  pendingDeepLink = null;

  if (envUrl || envToken) {
    const safeUrl = envUrl ? validateServerUrl(envUrl) : undefined;
    vault.applySessionOverride({
      serverUrl: safeUrl,
      token: envToken ?? undefined,
    });
  }

  const transport = new AraMainTransport(vault);
  const mcp = new McpConnections(vault);
  void mcp.connectionChanged();

  function registerMcp<Args extends unknown[], Result>(channel: string, handler: (...args: Args) => Promise<Result>) {
    ipcMain.handle(channel, (event, ...args: Args) => {
      if (!windows.isTrustedSender(event.senderFrame)) throw new Error('Unauthorized IPC sender.');
      return handler(...args);
    });
  }

  registerMcp('ara:mcp-list', () => mcp.list());
  registerMcp('ara:mcp-upsert', (input: McpServerUpsert) => mcp.upsert(input));
  registerMcp('ara:mcp-remove', (name: string) => mcp.remove(name));
  registerMcp('ara:mcp-set-enabled', (name: string, enabled: boolean, scope?: McpServerScope) =>
    mcp.setEnabled(name, enabled, scope));
  registerMcp('ara:mcp-reconnect', (name?: string) => mcp.reconnect(name));
  registerMcp('ara:sync-mcp-credentials', (runtimeId: string) => mcp.syncCredentialsForRuntime(runtimeId));

  const statusForSender = (senderId: number) => {
    const managed = windows.getBySender(senderId);
    return vault.getPublicStatus(managed?.startModule ?? startModule, {
      windowId: managed?.windowId ?? `win-${senderId}`,
      initialRecord: managed?.initialRecord ?? null,
      initialDeepLink: managed?.initialDeepLink ?? null,
    });
  };

  ipcMain.handle('ara:status', (event) => {
    if (!windows.isTrustedSender(event.senderFrame)) {
      throw new Error('Unauthorized IPC sender.');
    }
    return statusForSender(event.sender.id);
  });

  ipcMain.handle('ara:connect', async (event, input: AraConnectionInput) => {
    if (!windows.isTrustedSender(event.senderFrame)) {
      throw new Error('Unauthorized IPC sender.');
    }
    const safeUrl = validateServerUrl(input.serverUrl);
    await mcp.connectionChanged(() => {
      vault.updateConnection({
        envName: input.envName,
        label: input.label,
        serverUrl: safeUrl,
        token: input.token,
        clearToken: input.clearToken,
      });
      closeAllStreams();
    });
    const status = statusForSender(event.sender.id);
    for (const w of windows.list()) {
      windows.sendTo(w.win.webContents.id, 'ara:env-changed', statusForSender(w.win.webContents.id));
    }
    return status;
  });

  ipcMain.handle('ara:switch-env', async (event, envName: string) => {
    if (!windows.isTrustedSender(event.senderFrame)) {
      throw new Error('Unauthorized IPC sender.');
    }
    await mcp.connectionChanged(() => {
      vault.switchEnvironment(envName);
      closeAllStreams();
    });
    const status = statusForSender(event.sender.id);
    for (const w of windows.list()) {
      windows.sendTo(w.win.webContents.id, 'ara:env-changed', statusForSender(w.win.webContents.id));
    }
    return status;
  });

  ipcMain.handle('ara:open-window', (event, input?: OpenWindowInput) => {
    if (!windows.isTrustedSender(event.senderFrame)) {
      throw new Error('Unauthorized IPC sender.');
    }
    const created = windows.openTearOut(input, closeOwnerStreams);
    return { ok: true, windowId: created.windowId };
  });

  ipcMain.handle('ara:request', (event, input: AraRequestInput) => {
    if (!windows.isTrustedSender(event.senderFrame)) {
      throw new Error('Unauthorized IPC sender.');
    }
    if (typeof input.path === 'string' && input.path.split('?', 1)[0] === '/ag-ui') {
      pinCoDriverView(input.body, windows.getBySender(event.sender.id)?.windowId);
    }
    return transport.request(input);
  });

  ipcMain.handle('ara:subscribe', (event, streamId: string, path: string) => {
    if (!windows.isTrustedSender(event.senderFrame)) {
      throw new Error('Unauthorized IPC sender.');
    }
    const ownerId = event.sender.id;
    const stop = transport.openSseStream({
      method: 'GET',
      path,
      onOpen: () => sendStreamEvent(ownerId, { streamId, kind: 'open' }),
      onEvent: (data) => sendStreamEvent(ownerId, { streamId, kind: 'event', data }),
      onError: (error, status, code) => {
        streamsByOwner.get(ownerId)?.delete(streamId);
        sendStreamEvent(ownerId, { streamId, kind: 'error', error, status, code });
      },
      onDone: () => {
        streamsByOwner.get(ownerId)?.delete(streamId);
        sendStreamEvent(ownerId, { streamId, kind: 'done' });
      },
    });
    registerStream(ownerId, streamId, stop);
    return { ok: true };
  });

  ipcMain.handle('ara:stream-chat', (event, streamId: string, body: Record<string, unknown>) => {
    if (!windows.isTrustedSender(event.senderFrame)) {
      throw new Error('Unauthorized IPC sender.');
    }
    const ownerId = event.sender.id;
    pinCoDriverView(body, windows.getBySender(ownerId)?.windowId);
    const stop = transport.openSseStream({
      method: 'POST',
      path: '/ag-ui',
      body,
      onOpen: () => sendStreamEvent(ownerId, { streamId, kind: 'open' }),
      onEvent: (data) => sendStreamEvent(ownerId, { streamId, kind: 'event', data }),
      onError: (error, status, code) => {
        streamsByOwner.get(ownerId)?.delete(streamId);
        sendStreamEvent(ownerId, { streamId, kind: 'error', error, status, code });
      },
      onDone: () => {
        streamsByOwner.get(ownerId)?.delete(streamId);
        sendStreamEvent(ownerId, { streamId, kind: 'done' });
      },
    });
    registerStream(ownerId, streamId, stop);
    return { ok: true };
  });

  ipcMain.handle('ara:unsubscribe', (event, streamId: string) => {
    if (!windows.isTrustedSender(event.senderFrame)) {
      throw new Error('Unauthorized IPC sender.');
    }
    removeStream(event.sender.id, streamId);
    return { ok: true };
  });

  windows.create({
    moduleId: initialDeepLink?.moduleId ?? startModule,
    recordId: initialDeepLink?.recordId ?? null,
    deepLink: initialDeepLink,
    onClosed: closeOwnerStreams,
  });

  app.on('activate', () => {
    if (windows.list().length === 0) {
      windows.create({ moduleId: startModule, onClosed: closeOwnerStreams });
    }
  });
});

app.on('window-all-closed', () => {
  closeAllStreams();
  if (process.platform !== 'darwin') {
    app.quit();
  }
});
