import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { dirname } from 'node:path';
import type { CredentialStorageMode } from '../shared/ipc';

export interface SafeStorageLike {
  isEncryptionAvailable(): boolean;
  getSelectedStorageBackend?: () => string;
  encryptString(plainText: string): Buffer;
  decryptString(encrypted: Buffer): string;
}

interface StoredConfigFile {
  serverUrl?: string;
  encryptedTokenBase64?: string;
}

const SAFE_LINUX_BACKENDS = new Set(['gnome_libsecret', 'kwallet', 'kwallet5', 'kwallet6']);

export interface StorageCapability {
  storageMode: CredentialStorageMode;
  backend: string;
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
  private serverUrl: string;
  private token: string | null = null;
  private readonly storagePath: string | null;
  private readonly safeStorage: SafeStorageLike | null;
  private readonly platform: NodeJS.Platform;

  constructor(options: {
    defaultServerUrl: string;
    storagePath?: string | null;
    safeStorage?: SafeStorageLike | null;
    platform?: NodeJS.Platform;
  }) {
    this.serverUrl = options.defaultServerUrl;
    this.storagePath = options.storagePath ?? null;
    this.safeStorage = options.safeStorage ?? null;
    this.platform = options.platform ?? process.platform;
    this.loadFromDisk();
  }

  getCapability(): StorageCapability {
    return assessStorageCapability(this.safeStorage, this.platform);
  }

  getServerUrl(): string {
    return this.serverUrl;
  }

  /** Strictly internal to Electron main process — never serialize to renderer. */
  getToken(): string | null {
    return this.token;
  }

  getPublicStatus(startModule: string | null = null) {
    const cap = this.getCapability();
    return {
      serverUrl: this.serverUrl,
      hasToken: Boolean(this.token && this.token.length > 0),
      storageMode: cap.storageMode,
      backend: cap.backend,
      startModule,
    };
  }

  /** Apply ephemeral runtime overrides (e.g., env vars) without touching disk. */
  applySessionOverride(input: { serverUrl?: string; token?: string | null }): void {
    if (input.serverUrl) {
      this.serverUrl = input.serverUrl;
    }
    if (input.token !== undefined) {
      this.token = input.token && input.token.trim() ? input.token.trim() : null;
    }
  }

  updateConnection(input: { serverUrl: string; token?: string | null; clearToken?: boolean }): void {
    this.serverUrl = input.serverUrl;
    if (input.clearToken) {
      this.token = null;
    } else if (typeof input.token === 'string' && input.token.trim().length > 0) {
      this.token = input.token.trim();
    }
    this.saveToDisk();
  }

  private loadFromDisk(): void {
    if (!this.storagePath || !existsSync(this.storagePath)) return;
    try {
      const parsed = JSON.parse(readFileSync(this.storagePath, 'utf-8')) as StoredConfigFile;
      if (typeof parsed.serverUrl === 'string' && parsed.serverUrl.trim()) {
        this.serverUrl = parsed.serverUrl.trim();
      }
      const cap = this.getCapability();
      if (
        cap.storageMode === 'keychain' &&
        this.safeStorage &&
        typeof parsed.encryptedTokenBase64 === 'string' &&
        parsed.encryptedTokenBase64.length > 0
      ) {
        const cipher = Buffer.from(parsed.encryptedTokenBase64, 'base64');
        const plain = this.safeStorage.decryptString(cipher).trim();
        if (plain) this.token = plain;
      }
    } catch {
      // Ignore corrupt or unreadable stored config; keep defaults cleanly.
    }
  }

  private saveToDisk(): void {
    if (!this.storagePath) return;
    const cap = this.getCapability();
    const payload: StoredConfigFile = { serverUrl: this.serverUrl };
    if (cap.storageMode === 'keychain' && this.safeStorage && this.token) {
      const cipher = this.safeStorage.encryptString(this.token);
      payload.encryptedTokenBase64 = cipher.toString('base64');
    }
    mkdirSync(dirname(this.storagePath), { recursive: true, mode: 0o700 });
    const tmp = `${this.storagePath}.tmp.${process.pid}`;
    writeFileSync(tmp, `${JSON.stringify(payload, null, 2)}\n`, { mode: 0o600 });
    renameSync(tmp, this.storagePath);
  }
}
