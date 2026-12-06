import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { dirname } from 'node:path';
import type {
  AraBridgeStatus,
  CredentialStorageMode,
  DeepLinkTarget,
  EnvironmentSummary,
} from '../shared/ipc';

export interface SafeStorageLike {
  isEncryptionAvailable(): boolean;
  getSelectedStorageBackend?: () => string;
  encryptString(plainText: string): Buffer;
  decryptString(encrypted: Buffer): string;
}

interface StoredEnvEntry {
  name: string;
  label: string;
  serverUrl: string;
  encryptedTokenBase64?: string;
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
    const rawBackend =
      typeof storage.getSelectedStorageBackend === 'function'
        ? storage.getSelectedStorageBackend()
        : 'unknown';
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
    return this.currentEntry().token;
  }

  listEnvironments(): EnvironmentSummary[] {
    return [...this.envs.values()].map((entry) => ({
      name: entry.name,
      label: entry.label,
      serverUrl: entry.serverUrl,
      hasToken: Boolean(entry.token && entry.token.length > 0),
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
      hasToken: Boolean(cur.token && cur.token.length > 0),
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
    if (input.serverUrl) existing.serverUrl = input.serverUrl;
    if (input.label?.trim()) existing.label = input.label.trim();
    if (input.token !== undefined) {
      existing.token = input.token && input.token.trim() ? input.token.trim() : null;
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
    existing.serverUrl = input.serverUrl;
    if (input.label?.trim()) {
      existing.label = input.label.trim();
    }
    if (input.clearToken) {
      existing.token = null;
    } else if (typeof input.token === 'string' && input.token.trim().length > 0) {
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
            token: this.decryptToken(raw.encryptedTokenBase64),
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
          token: this.decryptToken(parsed.encryptedTokenBase64),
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
      if (cap.storageMode === 'keychain' && this.safeStorage && entry.token) {
        item.encryptedTokenBase64 = this.safeStorage.encryptString(entry.token).toString('base64');
      }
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
