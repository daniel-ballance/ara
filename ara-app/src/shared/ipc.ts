export type CredentialStorageMode = 'keychain' | 'session-memory';

export type ApiMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

export interface EnvironmentSummary {
  name: string;
  label: string;
  serverUrl: string;
  hasToken: boolean;
  autonomyCeiling?: 'observe' | 'assist';
}

export interface DeepLinkTarget {
  env?: string | null;
  moduleId: string;
  recordId?: string | null;
}

export interface AraBridgeStatus {
  windowId: string;
  activeEnv: string;
  environments: EnvironmentSummary[];
  serverUrl: string;
  hasToken: boolean;
  storageMode: CredentialStorageMode;
  backend: string;
  startModule: string | null;
  initialRecord: string | null;
  initialDeepLink: DeepLinkTarget | null;
}

export interface AraConnectionInput {
  envName?: string;
  label?: string;
  serverUrl: string;
  token?: string | null;
  clearToken?: boolean;
}

export interface OpenWindowInput {
  moduleId?: string | null;
  recordId?: string | null;
  title?: string;
}

export interface AraRequestInput {
  method?: ApiMethod;
  path: string;
  body?: unknown;
}

export interface AraRequestResult<T = unknown> {
  ok: boolean;
  status: number;
  data: T | null;
  error?: string;
}

export interface AraStreamEvent {
  streamId: string;
  kind: 'event' | 'open' | 'error' | 'done';
  data?: unknown;
  error?: string;
}

export interface AraAppBridge {
  getStatus: () => Promise<AraBridgeStatus>;
  setConnection: (input: AraConnectionInput) => Promise<AraBridgeStatus>;
  switchEnvironment: (envName: string) => Promise<AraBridgeStatus>;
  openWindow: (input?: OpenWindowInput) => Promise<{ ok: boolean; windowId: string }>;
  request: <T = unknown>(input: AraRequestInput) => Promise<AraRequestResult<T>>;
  subscribe: (path: string, onEvent: (ev: AraStreamEvent) => void) => () => void;
  streamChat: (body: Record<string, unknown>, onEvent: (ev: AraStreamEvent) => void) => () => void;
  onDeepLink: (handler: (target: DeepLinkTarget) => void) => () => void;
  onEnvironmentChanged: (handler: (status: AraBridgeStatus) => void) => () => void;
}
