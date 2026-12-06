import { contextBridge, ipcRenderer } from 'electron';
import type {
  AraAppBridge,
  AraBridgeStatus,
  AraConnectionInput,
  AraRequestInput,
  AraRequestResult,
  AraStreamEvent,
  DeepLinkTarget,
  OpenWindowInput,
} from '../shared/ipc';

let streamSeq = 0;
const streamListeners = new Map<string, (ev: AraStreamEvent) => void>();
const deepLinkListeners = new Set<(target: DeepLinkTarget) => void>();
const envListeners = new Set<(status: AraBridgeStatus) => void>();

ipcRenderer.on('ara:stream-event', (_event, payload: AraStreamEvent) => {
  const listener = streamListeners.get(payload.streamId);
  if (!listener) return;
  listener(payload);
  if (payload.kind === 'done' || payload.kind === 'error') {
    streamListeners.delete(payload.streamId);
  }
});

ipcRenderer.on('ara:deep-link', (_event, target: DeepLinkTarget) => {
  for (const listener of deepLinkListeners) {
    listener(target);
  }
});

ipcRenderer.on('ara:env-changed', (_event, status: AraBridgeStatus) => {
  for (const listener of envListeners) {
    listener(status);
  }
});

function nextStreamId(prefix: string): string {
  streamSeq += 1;
  return `${prefix}-${streamSeq}`;
}

const api: AraAppBridge = {
  mcp: Object.freeze<AraAppBridge['mcp']>({
    list: () => ipcRenderer.invoke('ara:mcp-list'),
    upsert: (input) => ipcRenderer.invoke('ara:mcp-upsert', input),
    remove: (name) => ipcRenderer.invoke('ara:mcp-remove', name),
    setEnabled: (name, enabled, scope) => ipcRenderer.invoke('ara:mcp-set-enabled', name, enabled, scope),
    reconnect: (name) => ipcRenderer.invoke('ara:mcp-reconnect', name),
    syncCredentials: (runtimeId) => ipcRenderer.invoke('ara:sync-mcp-credentials', runtimeId),
  }),
  getStatus: () => ipcRenderer.invoke('ara:status') as Promise<AraBridgeStatus>,
  setConnection: (input: AraConnectionInput) =>
    ipcRenderer.invoke('ara:connect', input) as Promise<AraBridgeStatus>,
  switchEnvironment: (envName: string) =>
    ipcRenderer.invoke('ara:switch-env', envName) as Promise<AraBridgeStatus>,
  openWindow: (input?: OpenWindowInput) =>
    ipcRenderer.invoke('ara:open-window', input) as Promise<{ ok: boolean; windowId: string }>,
  request: <T = unknown>(input: AraRequestInput) =>
    ipcRenderer.invoke('ara:request', input) as Promise<AraRequestResult<T>>,
  subscribe: (path: string, onEvent: (ev: AraStreamEvent) => void) => {
    const id = nextStreamId('sse');
    streamListeners.set(id, onEvent);
    void ipcRenderer.invoke('ara:subscribe', id, path).catch(() => {
      streamListeners.get(id)?.({ streamId: id, kind: 'error', error: 'Could not subscribe to Ara events.' });
      streamListeners.delete(id);
    });
    return () => {
      streamListeners.delete(id);
      void ipcRenderer.invoke('ara:unsubscribe', id);
    };
  },
  streamChat: (body: Record<string, unknown>, onEvent: (ev: AraStreamEvent) => void) => {
    const id = nextStreamId('chat');
    streamListeners.set(id, onEvent);
    void ipcRenderer.invoke('ara:stream-chat', id, body).catch(() => {
      streamListeners.get(id)?.({ streamId: id, kind: 'error', error: 'Could not start the Ara turn.' });
      streamListeners.delete(id);
    });
    return () => {
      streamListeners.delete(id);
      void ipcRenderer.invoke('ara:unsubscribe', id);
    };
  },
  onDeepLink: (handler: (target: DeepLinkTarget) => void) => {
    deepLinkListeners.add(handler);
    return () => {
      deepLinkListeners.delete(handler);
    };
  },
  onEnvironmentChanged: (handler: (status: AraBridgeStatus) => void) => {
    envListeners.add(handler);
    return () => {
      envListeners.delete(handler);
    };
  },
};

contextBridge.exposeInMainWorld('araApp', Object.freeze(api));
