import type { AraAppBridge, AraRequestInput, OpenWindowInput } from '../../../shared/ipc';

declare global {
  interface Window {
    araApp?: AraAppBridge;
  }
}

/**
 * Strips Svelte 5 `$state` proxies before payloads cross Electron's
 * `contextBridge` / `ipcRenderer.invoke` structured-clone boundary.
 */
export function toIpcPlain<T>(value: T): T {
  if (value === undefined || value === null || typeof value !== 'object') {
    return value;
  }
  return JSON.parse(JSON.stringify(value)) as T;
}

export function getAraBridge(): AraAppBridge {
  if (typeof window === 'undefined' || !window.araApp) {
    throw new Error('Ara desktop bridge (window.araApp) is not available.');
  }
  const raw = window.araApp;
  return {
    mcp: {
      list: () => raw.mcp.list(),
      upsert: (input) => raw.mcp.upsert(toIpcPlain(input)),
      remove: (name) => raw.mcp.remove(name),
      setEnabled: (name, enabled, scope) => raw.mcp.setEnabled(name, enabled, scope),
      reconnect: (name) => raw.mcp.reconnect(name),
      syncCredentials: (runtimeId) => raw.mcp.syncCredentials(runtimeId),
    },
    getStatus: () => raw.getStatus(),
    setConnection: (input) => raw.setConnection(toIpcPlain(input)),
    switchEnvironment: (envName) => raw.switchEnvironment(envName),
    openWindow: (input?: OpenWindowInput) => raw.openWindow(input ? toIpcPlain(input) : undefined),
    request: <T = unknown>(input: AraRequestInput) => raw.request<T>(toIpcPlain(input)),
    subscribe: (path, onEvent) => raw.subscribe(path, onEvent),
    streamChat: (body, onEvent) => raw.streamChat(toIpcPlain(body), onEvent),
    onDeepLink: (handler) => raw.onDeepLink(handler),
    onEnvironmentChanged: (handler) => raw.onEnvironmentChanged(handler),
  };
}
