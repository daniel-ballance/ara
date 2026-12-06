import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import {
  assessStorageCapability,
  CredentialVault,
  type SafeStorageLike,
} from '../src/main/credentials';

const tempDirs: string[] = [];

function makeTempFile(name: string): string {
  const dir = mkdtempSync(join(tmpdir(), 'ara-app-creds-'));
  tempDirs.push(dir);
  return join(dir, name);
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop();
    if (dir) rmSync(dir, { recursive: true, force: true });
  }
});

describe('CredentialVault & Linux safeStorage guard', () => {
  it('refuses Linux basic_text fallback and keeps tokens strictly in session memory', () => {
    const storagePath = makeTempFile('connection.json');
    const basicTextStorage: SafeStorageLike = {
      isEncryptionAvailable: () => true,
      getSelectedStorageBackend: () => 'basic_text',
      encryptString: (plain) => Buffer.from(`enc:${plain}`),
      decryptString: (buf) => buf.toString('utf-8').replace(/^enc:/, ''),
    };

    expect(assessStorageCapability(basicTextStorage, 'linux')).toEqual({
      storageMode: 'session-memory',
      backend: 'basic_text',
    });

    const vault = new CredentialVault({
      defaultServerUrl: 'http://127.0.0.1:8000',
      storagePath,
      safeStorage: basicTextStorage,
      platform: 'linux',
    });
    vault.updateConnection({
      serverUrl: 'http://127.0.0.1:18099',
      token: 'super-secret-bearer',
    });

    // Token is kept in main memory, never written to disk, and never exposed in public status.
    expect(vault.getToken()).toBe('super-secret-bearer');
    const status = vault.getPublicStatus('fleet-ops');
    expect(status.serverUrl).toBe('http://127.0.0.1:18099');
    expect(status.hasToken).toBe(true);
    expect(status.storageMode).toBe('session-memory');
    expect(status.backend).toBe('basic_text');
    expect(status.startModule).toBe('fleet-ops');
    expect(status.activeEnv).toBe('local');
    expect(JSON.stringify(status)).not.toContain('super-secret-bearer');

    const diskContent = readFileSync(storagePath, 'utf-8');
    expect(diskContent).toContain('http://127.0.0.1:18099');
    expect(diskContent).not.toContain('super-secret-bearer');
    expect(diskContent).not.toContain('encryptedTokenBase64');
  });

  it('encrypts tokens to disk when a real OS keychain backend is active on Linux', () => {
    const storagePath = makeTempFile('connection.json');
    const libsecretStorage: SafeStorageLike = {
      isEncryptionAvailable: () => true,
      getSelectedStorageBackend: () => 'gnome_libsecret',
      encryptString: (plain) => Buffer.from(`sealed::${plain}`, 'utf-8'),
      decryptString: (buf) => buf.toString('utf-8').replace(/^sealed::/, ''),
    };

    const vault = new CredentialVault({
      defaultServerUrl: 'http://127.0.0.1:8000',
      storagePath,
      safeStorage: libsecretStorage,
      platform: 'linux',
    });
    vault.updateConnection({
      serverUrl: 'https://ara.internal.example',
      token: 'keychain-token-123',
    });

    const raw = readFileSync(storagePath, 'utf-8');
    expect(raw).not.toContain('keychain-token-123');
    expect(raw).toContain('encryptedTokenBase64');

    const reloaded = new CredentialVault({
      defaultServerUrl: 'http://127.0.0.1:8000',
      storagePath,
      safeStorage: libsecretStorage,
      platform: 'linux',
    });
    expect(reloaded.getToken()).toBe('keychain-token-123');
    expect(reloaded.getPublicStatus().storageMode).toBe('keychain');
  });

  it('applies session overrides without persisting env tokens to disk', () => {
    const storagePath = makeTempFile('connection.json');
    const vault = new CredentialVault({
      defaultServerUrl: 'http://127.0.0.1:8000',
      storagePath,
      safeStorage: null,
      platform: 'linux',
    });
    vault.applySessionOverride({
      serverUrl: 'http://127.0.0.1:18099',
      token: 'ephemeral-env-token',
    });
    expect(vault.getToken()).toBe('ephemeral-env-token');
    expect(vault.getServerUrl()).toBe('http://127.0.0.1:18099');
  });

  it('supports multiple named environments with independent URLs and tokens', () => {
    const storagePath = makeTempFile('multi-env.json');
    const libsecretStorage: SafeStorageLike = {
      isEncryptionAvailable: () => true,
      getSelectedStorageBackend: () => 'gnome_libsecret',
      encryptString: (plain) => Buffer.from(`sealed::${plain}`, 'utf-8'),
      decryptString: (buf) => buf.toString('utf-8').replace(/^sealed::/, ''),
    };
    const vault = new CredentialVault({
      defaultServerUrl: 'http://127.0.0.1:8000',
      storagePath,
      safeStorage: libsecretStorage,
      platform: 'linux',
    });
    vault.updateConnection({
      envName: 'staging',
      label: 'Staging',
      serverUrl: 'https://staging.ara.example',
      token: 'staging-secret',
    });
    expect(vault.getActiveEnvName()).toBe('staging');
    expect(vault.getServerUrl()).toBe('https://staging.ara.example');
    expect(vault.getToken()).toBe('staging-secret');

    vault.switchEnvironment('local');
    expect(vault.getActiveEnvName()).toBe('local');
    expect(vault.getServerUrl()).toBe('http://127.0.0.1:8000');
    expect(vault.getToken()).toBeNull();

    const reloaded = new CredentialVault({
      defaultServerUrl: 'http://127.0.0.1:8000',
      storagePath,
      safeStorage: libsecretStorage,
      platform: 'linux',
    });
    expect(reloaded.listEnvironments().map((e) => e.name).sort()).toEqual(['local', 'staging']);
    reloaded.switchEnvironment('staging');
    expect(reloaded.getToken()).toBe('staging-secret');
  });
});
