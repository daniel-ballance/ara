import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { dirname } from 'node:path';
import type {
  AraBridgeStatus,
  CredentialStorageMode,
  DeepLinkTarget,
  EnvironmentSummary,
  McpPublicTarget,
} from '../shared/ipc';

export interface SafeStorageLike {
  isEncryptionAvailable(): boolean;
  getSelectedStorageBackend?: () => string;
  encryptString(plainText: string): Buffer;
  decryptString(encrypted: Buffer): string;
}

export interface McpSecretEntry {
  araOrigin: string;
  targetDigest: string;
  envSecrets: Record<string, string>;
  headerSecrets: Record<string, string>;
}

interface McpVaultRecord extends McpSecretEntry {
  publicTarget?: McpPublicTarget;
}

interface ClearedMcpNames {
  env: string[];
  headers: string[];
}

interface StoredEnvEntry {
  name: string;
  label: string;
  serverUrl: string;
  encryptedTokenBase64?: string;
  encryptedMcpSecrets?: Record<string, string>;
  clearedMcpNames?: Record<string, ClearedMcpNames>;
}

interface StoredConfigFile {
  activeEnv?: string;
  environments?: StoredEnvEntry[];
  serverUrl?: string;
  encryptedTokenBase64?: string;
}

interface RuntimeEnvEntry {
  name: string;
  label: string;
  serverUrl: string;
  token: string | null;
  sessionToken?: { value: string | null };
  encryptedTokenBase64?: string;
  encryptedMcpSecrets?: Map<string, string>;
  mcpSecrets?: Map<string, McpVaultRecord>;
  clearedMcpNames?: Map<string, ClearedMcpNames>;
}

const SAFE_LINUX_BACKENDS = new Set(['gnome_libsecret', 'kwallet', 'kwallet5', 'kwallet6']);
const ENV_NAME_RE = /^[a-z0-9][a-z0-9_-]{0,47}$/;

export interface StorageCapability {
  storageMode: CredentialStorageMode;
  backend: string;
}

export function normalizeEnvName(raw: string): string {
  const cleaned = String(raw || '').trim().toLowerCase();
  if (!ENV_NAME_RE.test(cleaned)) {
    throw new Error(`Invalid environment name: ${raw}`);
  }
  return cleaned;
}

export function assessStorageCapability(
  storage: SafeStorageLike | null | undefined,
  platform: NodeJS.Platform = process.platform,
): StorageCapability {
  if (!storage) {
    return { storageMode: 'session-memory', backend: 'unavailable' };
  }
  let available = false;
  try {
    available = storage.isEncryptionAvailable();
  } catch {
    return { storageMode: 'session-memory', backend: 'unavailable' };
  }
  if (!available) {
    return { storageMode: 'session-memory', backend: 'unavailable' };
  }
  if (platform === 'linux') {
    let rawBackend: string | undefined;
    try {
      rawBackend = storage.getSelectedStorageBackend?.();
    } catch {
      return { storageMode: 'session-memory', backend: 'unavailable' };
    }
    const backend = String(rawBackend || 'unknown');
    // Refuse plaintext fallback (`basic_text`) on Linux; stay strictly in session memory.
    if (!SAFE_LINUX_BACKENDS.has(backend)) {
      return { storageMode: 'session-memory', backend };
    }
    return { storageMode: 'keychain', backend };
  }
  return {
    storageMode: 'keychain',
    backend: platform === 'darwin' ? 'keychain' : platform === 'win32' ? 'dpapi' : 'os-keychain',
  };
}

export class CredentialVault {
  private activeEnv = 'local';
  private readonly envs = new Map<string, RuntimeEnvEntry>();
  private readonly storagePath: string | null;
  private readonly safeStorage: SafeStorageLike | null;
  private readonly platform: NodeJS.Platform;

  constructor(options: {
    defaultServerUrl: string;
    storagePath?: string | null;
    safeStorage?: SafeStorageLike | null;
    platform?: NodeJS.Platform;
  }) {
    this.storagePath = options.storagePath ?? null;
    this.safeStorage = options.safeStorage ?? null;
    this.platform = options.platform ?? process.platform;
    this.envs.set('local', {
      name: 'local',
      label: 'Local',
      serverUrl: options.defaultServerUrl,
      token: null,
    });
    this.loadFromDisk();
  }

  getCapability(): StorageCapability {
    return assessStorageCapability(this.safeStorage, this.platform);
  }

  getActiveEnvName(): string {
    return this.activeEnv;
  }

  private currentEntry(): RuntimeEnvEntry {
    const entry = this.envs.get(this.activeEnv);
    if (entry) return entry;
    const first = this.envs.values().next().value;
    if (first) {
      this.activeEnv = first.name;
      return first;
    }
    const fallback: RuntimeEnvEntry = {
      name: 'local',
      label: 'Local',
      serverUrl: 'http://127.0.0.1:8000',
      token: null,
    };
    this.envs.set('local', fallback);
    this.activeEnv = 'local';
    return fallback;
  }

  getServerUrl(): string {
    return this.currentEntry().serverUrl;
  }

  /** Strictly internal to Electron main process — never serialize to renderer. */
  getToken(): string | null {
    return this.tokenFor(this.currentEntry());
  }

  private tokenFor(entry: RuntimeEnvEntry): string | null {
    return entry.sessionToken ? entry.sessionToken.value : entry.token ?? this.decryptToken(entry.encryptedTokenBase64);
  }

  private readMcpRecord(name: string): McpVaultRecord | null {
    const entry = this.currentEntry();
    let secrets = entry.mcpSecrets?.get(name);
    if (!secrets) {
      const plain = this.decryptToken(entry.encryptedMcpSecrets?.get(name));
      if (plain) {
        try {
          secrets = JSON.parse(plain) as McpVaultRecord;
          const cleared = entry.clearedMcpNames?.get(name);
          if (cleared) {
            for (const key of cleared.env) delete secrets.envSecrets[key];
            for (const key of Object.keys(secrets.headerSecrets)) {
              if (cleared.headers.includes(key.toLowerCase())) delete secrets.headerSecrets[key];
            }
          }
        } catch {
          return null;
        }
      }
    }
    return secrets?.araOrigin === new URL(entry.serverUrl).origin ? structuredClone(secrets) : null;
  }

  getMcpSecrets(name: string): McpSecretEntry | null {
    const record = this.readMcpRecord(name);
    if (!record) return null;
    const { araOrigin, targetDigest, envSecrets, headerSecrets } = record;
    return { araOrigin, targetDigest, envSecrets, headerSecrets };
  }

  getMcpPublicTarget(name: string, digest: string | null): McpPublicTarget | undefined {
    const record = this.readMcpRecord(name);
    return record?.targetDigest === digest ? record.publicTarget : undefined;
  }

  setMcpSecrets(
    name: string, secrets: McpSecretEntry, publicTarget?: McpPublicTarget, cleared?: ClearedMcpNames,
  ): void {
    const entry = this.currentEntry();
    if (secrets.araOrigin !== new URL(entry.serverUrl).origin) throw new Error('MCP credential origin changed.');
    (entry.mcpSecrets ??= new Map()).set(name, structuredClone({ ...secrets, publicTarget }));
    // Keep explicit clears effective if the old ciphertext cannot currently be replaced.
    if (cleared && (cleared.env.length || cleared.headers.length) && entry.encryptedMcpSecrets?.has(name)) {
      const old = entry.clearedMcpNames?.get(name);
      (entry.clearedMcpNames ??= new Map()).set(name, {
        env: [...new Set([...(old?.env ?? []), ...cleared.env])],
        headers: [...new Set([...(old?.headers ?? []), ...cleared.headers])],
      });
    }
    this.saveToDisk();
  }

  deleteMcpSecrets(name: string): void {
    const entry = this.currentEntry();
    entry.mcpSecrets?.delete(name);
    entry.encryptedMcpSecrets?.delete(name);
    entry.clearedMcpNames?.delete(name);
    this.saveToDisk();
  }

  listMcpSecretsForOrigin(araOrigin: string): Array<[string, McpSecretEntry]> {
    const entry = this.currentEntry();
    if (araOrigin !== new URL(entry.serverUrl).origin) return [];
    const names = new Set([...entry.mcpSecrets?.keys() ?? [], ...entry.encryptedMcpSecrets?.keys() ?? []]);
    return [...names].flatMap((name) => {
      const secrets = this.getMcpSecrets(name);
      return secrets ? [[name, secrets]] : [];
    });
  }

  private repoint(entry: RuntimeEnvEntry, serverUrl: string): void {
    if (new URL(entry.serverUrl).origin !== new URL(serverUrl).origin) {
      entry.token = null;
      entry.sessionToken = undefined;
      entry.clearedMcpNames = undefined;
      entry.encryptedTokenBase64 = undefined;
      entry.mcpSecrets = undefined;
      entry.encryptedMcpSecrets = undefined;
    }
    entry.serverUrl = serverUrl;
  }

  listEnvironments(): EnvironmentSummary[] {
    return [...this.envs.values()].map((entry) => ({
      name: entry.name,
      label: entry.label,
      serverUrl: entry.serverUrl,
      hasToken: Boolean(this.tokenFor(entry)),
    }));
  }

  getPublicStatus(
    startModule: string | null = null,
    options?: {
      windowId?: string;
      initialRecord?: string | null;
      initialDeepLink?: DeepLinkTarget | null;
    },
  ): AraBridgeStatus {
    const cap = this.getCapability();
    const cur = this.currentEntry();
    return {
      windowId: options?.windowId ?? 'win-main',
      activeEnv: cur.name,
      environments: this.listEnvironments(),
      serverUrl: cur.serverUrl,
      hasToken: Boolean(this.getToken()),
      storageMode: cap.storageMode,
      backend: cap.backend,
      startModule,
      initialRecord: options?.initialRecord ?? null,
      initialDeepLink: options?.initialDeepLink ?? null,
    };
  }

  switchEnvironment(envName: string): void {
    const normalized = normalizeEnvName(envName);
    if (!this.envs.has(normalized)) {
      throw new Error(`Unknown environment: ${envName}`);
    }
    this.activeEnv = normalized;
    this.saveToDisk();
  }

  /** Apply ephemeral runtime overrides (e.g., env vars) without touching disk. */
  applySessionOverride(input: {
    envName?: string;
    label?: string;
    serverUrl?: string;
    token?: string | null;
  }): void {
    const targetName = input.envName ? normalizeEnvName(input.envName) : this.activeEnv;
    const existing = this.envs.get(targetName) ?? {
      name: targetName,
      label: input.label?.trim() || targetName,
      serverUrl: input.serverUrl || this.getServerUrl(),
      token: null,
    };
    if (input.serverUrl) this.repoint(existing, input.serverUrl);
    if (input.label?.trim()) existing.label = input.label.trim();
    if (input.token !== undefined) {
      existing.sessionToken = { value: input.token?.trim() || null };
    }
    this.envs.set(targetName, existing);
    this.activeEnv = targetName;
  }

  updateConnection(input: {
    envName?: string;
    label?: string;
    serverUrl: string;
    token?: string | null;
    clearToken?: boolean;
  }): void {
    const targetName = input.envName ? normalizeEnvName(input.envName) : this.activeEnv;
    const existing = this.envs.get(targetName) ?? {
      name: targetName,
      label: input.label?.trim() || targetName,
      serverUrl: input.serverUrl,
      token: null,
    };
    this.repoint(existing, input.serverUrl);
    if (input.label?.trim()) {
      existing.label = input.label.trim();
    }
    if (input.clearToken) {
      existing.sessionToken = undefined;
      existing.encryptedTokenBase64 = undefined;
      existing.token = null;
    } else if (typeof input.token === 'string' && input.token.trim().length > 0) {
      existing.sessionToken = undefined;
      existing.token = input.token.trim();
    }
    this.envs.set(targetName, existing);
    this.activeEnv = targetName;
    this.saveToDisk();
  }

  private decryptToken(encoded: string | undefined): string | null {
    const cap = this.getCapability();
    if (cap.storageMode !== 'keychain' || !this.safeStorage || !encoded) {
      return null;
    }
    try {
      const plain = this.safeStorage.decryptString(Buffer.from(encoded, 'base64')).trim();
      return plain || null;
    } catch {
      return null;
    }
  }

  private loadFromDisk(): void {
    if (!this.storagePath || !existsSync(this.storagePath)) return;
    try {
      const parsed = JSON.parse(readFileSync(this.storagePath, 'utf-8')) as StoredConfigFile;
      if (Array.isArray(parsed.environments) && parsed.environments.length > 0) {
        this.envs.clear();
        for (const raw of parsed.environments) {
          if (!raw || typeof raw.name !== 'string' || typeof raw.serverUrl !== 'string') continue;
          const name = normalizeEnvName(raw.name);
          this.envs.set(name, {
            name,
            label: typeof raw.label === 'string' && raw.label.trim() ? raw.label.trim() : name,
            serverUrl: raw.serverUrl.trim(),
            token: null,
            encryptedTokenBase64: raw.encryptedTokenBase64,
            encryptedMcpSecrets: new Map(Object.entries(raw.encryptedMcpSecrets ?? {})),
            clearedMcpNames: new Map(Object.entries(raw.clearedMcpNames ?? {})),
          });
        }
        if (typeof parsed.activeEnv === 'string' && this.envs.has(parsed.activeEnv)) {
          this.activeEnv = parsed.activeEnv;
        }
      } else if (typeof parsed.serverUrl === 'string' && parsed.serverUrl.trim()) {
        // Backward-compatible upgrade from Phase 3 single-env file.
        this.envs.set('local', {
          name: 'local',
          label: 'Local',
          serverUrl: parsed.serverUrl.trim(),
          token: null,
          encryptedTokenBase64: parsed.encryptedTokenBase64,
        });
        this.activeEnv = 'local';
      }
    } catch {
      // Ignore corrupt stored config; keep defaults cleanly.
    }
  }

  private saveToDisk(): void {
    if (!this.storagePath) return;
    const cap = this.getCapability();
    const environments: StoredEnvEntry[] = [];
    for (const entry of this.envs.values()) {
      const item: StoredEnvEntry = {
        name: entry.name,
        label: entry.label,
        serverUrl: entry.serverUrl,
      };
      if (cap.storageMode === 'keychain' && this.safeStorage) {
        const encrypt = (plain: string): string | undefined => {
          try {
            return this.safeStorage?.encryptString(plain).toString('base64');
          } catch {
            return undefined;
          }
        };
        if (entry.token) entry.encryptedTokenBase64 = encrypt(entry.token) ?? entry.encryptedTokenBase64;
        for (const [name, secrets] of entry.mcpSecrets ?? []) {
          const encrypted = encrypt(JSON.stringify(secrets));
          if (encrypted) {
            (entry.encryptedMcpSecrets ??= new Map()).set(name, encrypted);
            entry.clearedMcpNames?.delete(name);
          }
        }
      }
      item.encryptedTokenBase64 = entry.encryptedTokenBase64;
      if (entry.encryptedMcpSecrets?.size) item.encryptedMcpSecrets = Object.fromEntries(entry.encryptedMcpSecrets);
      if (entry.clearedMcpNames?.size) item.clearedMcpNames = Object.fromEntries(entry.clearedMcpNames);
      environments.push(item);
    }
    const payload: StoredConfigFile = {
      activeEnv: this.activeEnv,
      environments,
    };
    mkdirSync(dirname(this.storagePath), { recursive: true, mode: 0o700 });
    const tmp = `${this.storagePath}.tmp.${process.pid}`;
    writeFileSync(tmp, `${JSON.stringify(payload, null, 2)}\n`, { mode: 0o600 });
    renameSync(tmp, this.storagePath);
  }
}
