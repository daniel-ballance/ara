import { vi } from 'vitest';
import type {
  AraAppBridge,
  AraBridgeStatus,
  AraRequestInput,
  AraRequestResult,
  McpBridge,
} from '../src/shared/ipc';

const DEFAULT_STATUS: AraBridgeStatus = {
  windowId: 'win-test',
  activeEnv: 'local',
  environments: [{ name: 'local', label: 'Local', serverUrl: 'http://127.0.0.1:8000', hasToken: false }],
  serverUrl: 'http://127.0.0.1:8000',
  hasToken: false,
  storageMode: 'session-memory',
  backend: 'test',
  startModule: null,
  initialRecord: null,
  initialDeepLink: null,
};

function defaultMcpBridge(): McpBridge {
  return {
    list: vi.fn(async () => ({ servers: [], allowStdio: false })),
    upsert: vi.fn(async () => ({ ok: true as const, servers: [], allowStdio: false })),
    remove: vi.fn(async () => ({ ok: true as const, servers: [], allowStdio: false })),
    setEnabled: vi.fn(async () => ({ ok: true as const, servers: [], allowStdio: false })),
    reconnect: vi.fn(async () => ({ servers: [], allowStdio: false })),
    syncCredentials: vi.fn(async () => {}),
  };
}

export interface MockBridgeOverrides extends Partial<Omit<AraAppBridge, 'request'>> {
  request?: (input: AraRequestInput) => Promise<AraRequestResult<unknown>>;
}

export function createMockAraBridge(overrides: MockBridgeOverrides = {}): AraAppBridge {
  const { request: customRequest, ...rest } = overrides;
  const fallbackRequest = vi.fn(async (): Promise<AraRequestResult<unknown>> => ({
    ok: true,
    status: 200,
    data: {},
  }));
  const request: AraAppBridge['request'] = async <T = unknown>(input: AraRequestInput) => {
    const res = customRequest ? await customRequest(input) : await fallbackRequest();
    return res as AraRequestResult<T>;
  };
  return {
    mcp: defaultMcpBridge(),
    getStatus: vi.fn(async () => DEFAULT_STATUS),
    setConnection: vi.fn(async () => DEFAULT_STATUS),
    switchEnvironment: vi.fn(async () => DEFAULT_STATUS),
    openWindow: vi.fn(async () => ({ ok: true, windowId: 'win-2' })),
    request,
    subscribe: vi.fn(() => () => {}),
    streamChat: vi.fn(() => () => {}),
    onDeepLink: vi.fn(() => () => {}),
    onEnvironmentChanged: vi.fn(() => () => {}),
    ...rest,
  };
}
