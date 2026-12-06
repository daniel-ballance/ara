import { contextBridge, ipcRenderer } from 'electron';
import type {
  AraAppBridge,
  AraBridgeStatus,
  AraConnectionInput,
  AraRequestInput,
  AraRequestResult,
  AraStreamEvent,
} from '../shared/ipc';

let streamSeq = 0;
const streamListeners = new Map<string, (ev: AraStreamEvent) => void>();

ipcRenderer.on('ara:stream-event', (_event, payload: AraStreamEvent) => {
  const listener = streamListeners.get(payload.streamId);
  if (!listener) return;
  listener(payload);
  if (payload.kind === 'done' || payload.kind === 'error') {
    streamListeners.delete(payload.streamId);
  }
});

function nextStreamId(prefix: string): string {
  streamSeq += 1;
  return `${prefix}-${streamSeq}`;
}

const api: AraAppBridge = {
  getStatus: () => ipcRenderer.invoke('ara:status') as Promise<AraBridgeStatus>,
  setConnection: (input: AraConnectionInput) =>
    ipcRenderer.invoke('ara:connect', input) as Promise<AraBridgeStatus>,
  request: <T = unknown>(input: AraRequestInput) =>
    ipcRenderer.invoke('ara:request', input) as Promise<AraRequestResult<T>>,
  subscribe: (path: string, onEvent: (ev: AraStreamEvent) => void) => {
    const id = nextStreamId('sse');
    streamListeners.set(id, onEvent);
    void ipcRenderer.invoke('ara:subscribe', id, path);
    return () => {
      streamListeners.delete(id);
      void ipcRenderer.invoke('ara:unsubscribe', id);
    };
  },
  streamChat: (body: Record<string, unknown>, onEvent: (ev: AraStreamEvent) => void) => {
    const id = nextStreamId('chat');
    streamListeners.set(id, onEvent);
    void ipcRenderer.invoke('ara:stream-chat', id, body);
    return () => {
      streamListeners.delete(id);
      void ipcRenderer.invoke('ara:unsubscribe', id);
    };
  },
};

contextBridge.exposeInMainWorld('araApp', Object.freeze(api));
