import type { McpErrorCode } from '@ara/ui/protocol/extensions';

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
  status?: number;
  code?: string;
  data?: unknown;
  error?: string;
}

export interface AraAppBridge {
  mcp: McpBridge;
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

export type McpServerScope = 'user' | 'workspace';
export type McpSecretChanges = Record<string, string | null>;

export type McpPublicTarget =
  | { transport: 'http'; url: string; headerNames: string[] }
  | { transport: 'stdio'; command: string; args: string[]; cwd?: string; publicEnv: Record<string, string>; envNames: string[] };

export interface McpServerSummary {
  name: string;
  scope: McpServerScope | 'runtime';
  transport: 'http' | 'stdio' | 'in_process' | 'unknown';
  target: string;
  enabled: boolean;
  state: string;
  toolCount: number | null;
  lastError: string | null;
  errorCode: McpErrorCode | null;
  managedSecrets: boolean;
  headerNames: string[];
  envNames: string[];
  targetDigest: string | null;
  hasCredentials: boolean;
  hasLiteralCredentials: boolean;
  publicTarget?: McpPublicTarget;
}

export type McpServerUpsert = McpPublicTarget & {
  name: string;
  enabled: boolean;
  managedSecrets: boolean;
  envSecrets?: McpSecretChanges;
  headerSecrets?: McpSecretChanges;
};

export interface McpConnectionList {
  servers: McpServerSummary[];
  allowStdio: boolean;
}

export type McpConnectionMutation = McpConnectionList & (
  | { ok: true; syncPending?: false }
  | { ok: true; syncPending: true; warning: string }
);

export interface McpBridge {
  list: () => Promise<McpConnectionList>;
  upsert: (input: McpServerUpsert) => Promise<McpConnectionMutation>;
  remove: (name: string) => Promise<McpConnectionMutation>;
  setEnabled: (name: string, enabled: boolean, scope?: McpServerScope) => Promise<McpConnectionMutation>;
  reconnect: (name?: string) => Promise<McpConnectionList>;
  syncCredentials: (runtimeId: string) => Promise<void>;
}
