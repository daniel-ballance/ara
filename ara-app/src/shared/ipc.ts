export type CredentialStorageMode = 'keychain' | 'session-memory';

export type ApiMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

export interface AraBridgeStatus {
  serverUrl: string;
  hasToken: boolean;
  storageMode: CredentialStorageMode;
  backend: string;
  startModule: string | null;
}

export interface AraConnectionInput {
  serverUrl: string;
  token?: string | null;
  clearToken?: boolean;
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
  request: <T = unknown>(input: AraRequestInput) => Promise<AraRequestResult<T>>;
  subscribe: (path: string, onEvent: (ev: AraStreamEvent) => void) => () => void;
  streamChat: (body: Record<string, unknown>, onEvent: (ev: AraStreamEvent) => void) => () => void;
}
