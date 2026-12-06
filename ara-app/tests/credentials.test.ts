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

const credential = (araOrigin: string, secret: string) => ({
  araOrigin, targetDigest: 'a'.repeat(64), envSecrets: { API_KEY: secret }, headerSecrets: { session: `${secret}-session` },
});

describe('MCP credential storage', () => {
  it('encrypts independent environment entries and preserves ciphertext across temporary keychain loss', () => {
    const storagePath = makeTempFile('mcp.json');
    const local = 'http://127.0.0.1:8000';
    const remote = 'https://ara.example';
    let backend = 'gnome_libsecret';
    const safeStorage: SafeStorageLike = {
      isEncryptionAvailable: () => true,
      getSelectedStorageBackend: () => backend,
      encryptString: (plain) => Buffer.from(`sealed:${plain}`),
      decryptString: (cipher) => cipher.toString().slice(7),
    };
    const options = { defaultServerUrl: local, storagePath, safeStorage, platform: 'linux' as const };
    const vault = new CredentialVault(options);
    vault.updateConnection({ serverUrl: local, token: 'local-token' });
    vault.setMcpSecrets('tools', credential(local, 'local-key'));
    vault.updateConnection({ envName: 'staging', serverUrl: remote, token: 'stage-token' });
    vault.setMcpSecrets('tools', credential(remote, 'stage-key'));

    const onDisk = JSON.parse(readFileSync(storagePath, 'utf-8'));
    expect(JSON.stringify(onDisk)).not.toMatch(/local-key|stage-key|local-token|stage-token/);
    expect(JSON.stringify(vault.getPublicStatus())).not.toMatch(/API_KEY|stage-key|local-key|stage-token/);
    expect(onDisk.environments.every((entry: { encryptedMcpSecrets?: { tools?: string } }) =>
      Boolean(entry.encryptedMcpSecrets?.tools))).toBe(true);

    backend = 'basic_text';
    const fallback = new CredentialVault(options);
    fallback.switchEnvironment('local');
    expect(fallback.getToken()).toBeNull();
    expect(fallback.getMcpSecrets('tools')).toBeNull();
    expect(JSON.parse(readFileSync(storagePath, 'utf-8')).environments).toEqual(onDisk.environments);

    backend = 'gnome_libsecret';
    expect(fallback.getToken()).toBe('local-token');
    expect(fallback.listMcpSecretsForOrigin(local)).toEqual([['tools', credential(local, 'local-key')]]);
    expect(fallback.listMcpSecretsForOrigin(remote)).toEqual([]);
    fallback.switchEnvironment('staging');
    expect(fallback.getMcpSecrets('tools')).toEqual(credential(remote, 'stage-key'));
    fallback.deleteMcpSecrets('tools');
    expect(new CredentialVault(options).getMcpSecrets('tools')).toBeNull();
  });

  it('pins the daemon token and MCP secrets to each Ara origin', () => {
    const local = 'http://127.0.0.1:8000';
    const remote = 'https://ara.example';
    const vault = new CredentialVault({ defaultServerUrl: local });
    vault.updateConnection({ serverUrl: local, token: 'old-token' });
    vault.setMcpSecrets('tools', credential(local, 'mcp-key'));
    vault.updateConnection({ serverUrl: `${local}/ignored` });
    expect(vault.getToken()).toBe('old-token');
    expect(vault.getMcpSecrets('tools')).toEqual(credential(local, 'mcp-key'));
    vault.updateConnection({ serverUrl: remote });
    expect(vault.getToken()).toBeNull();
    expect(vault.getMcpSecrets('tools')).toBeNull();
    expect(vault.listMcpSecretsForOrigin(local)).toEqual([]);
    vault.updateConnection({ serverUrl: local, token: 'new-token' });
    expect(vault.getToken()).toBe('new-token');
    expect(vault.getMcpSecrets('tools')).toBeNull();
  });

  it.each(['basic_text', 'unknown', 'unavailable'])('keeps new MCP credentials in memory with a %s backend', (backend) => {
    const url = 'http://127.0.0.1:8000';
    const storagePath = makeTempFile('connection.json');
    const options = {
      defaultServerUrl: url, storagePath, platform: 'linux' as const, safeStorage: {
        isEncryptionAvailable: () => backend !== 'unavailable',
        getSelectedStorageBackend: () => backend,
        encryptString: () => { throw new Error('Plaintext backend must not encrypt'); },
        decryptString: () => { throw new Error('Plaintext backend must not decrypt'); },
      },
    };
    const vault = new CredentialVault(options);
    vault.setMcpSecrets('tools', credential(url, 'memory-secret'));
    expect(vault.getMcpSecrets('tools')).toEqual(credential(url, 'memory-secret'));
    expect(readFileSync(storagePath, 'utf-8')).not.toContain('encryptedMcpSecrets');
    expect(new CredentialVault(options).getMcpSecrets('tools')).toBeNull();
  });
});

it('preserves inaccessible ciphertext while preventing a cleared header from returning on restart', () => {
  const url = 'http://127.0.0.1:8000';
  const storagePath = makeTempFile('mcp-clear.json');
  let available = true;
  const options = {
    defaultServerUrl: url, storagePath, platform: 'linux' as const, safeStorage: {
      isEncryptionAvailable: () => available,
      getSelectedStorageBackend: () => 'gnome_libsecret',
      encryptString: (plain: string) => Buffer.from(plain),
      decryptString: (cipher: Buffer) => cipher.toString(),
    },
  };
  const vault = new CredentialVault(options);
  const input = credential(url, 'first');
  vault.setMcpSecrets('tools', { ...input, headerSecrets: { Session: 'clear-me' } });
  const before = JSON.parse(readFileSync(storagePath, 'utf-8')).environments[0].encryptedMcpSecrets;
  available = false;
  const unavailable = new CredentialVault(options);
  unavailable.setMcpSecrets('tools', { ...input, envSecrets: {}, headerSecrets: {} }, undefined, { env: [], headers: ['session'] });
  expect(JSON.parse(readFileSync(storagePath, 'utf-8')).environments[0].encryptedMcpSecrets).toEqual(before);
  available = true;
  expect(new CredentialVault(options).getMcpSecrets('tools')).toEqual({ ...input, headerSecrets: {} });
});

it('keeps an environment token override out of later MCP credential saves', () => {
  const url = 'http://127.0.0.1:8000';
  const storagePath = makeTempFile('ephemeral.json');
  const options = {
    defaultServerUrl: url, storagePath, platform: 'linux' as const, safeStorage: {
      isEncryptionAvailable: () => true,
      getSelectedStorageBackend: () => 'gnome_libsecret',
      encryptString: (plain: string) => Buffer.from(plain),
      decryptString: (cipher: Buffer) => cipher.toString(),
    },
  };
  const vault = new CredentialVault(options);
  vault.updateConnection({ serverUrl: url, token: 'stored-token' });
  vault.applySessionOverride({ token: 'ephemeral-token' });
  vault.setMcpSecrets('tools', credential(url, 'mcp-key'));
  expect(vault.getToken()).toBe('ephemeral-token');
  expect(new CredentialVault(options).getToken()).toBe('stored-token');
});
