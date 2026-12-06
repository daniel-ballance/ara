import { createHash } from 'node:crypto';
import { describe, expect, it } from 'vitest';
import { CredentialVault } from '../src/main/credentials';
import { McpConnections } from '../src/main/mcpConnections';
import { validateApiPath, type FetchLike } from '../src/main/transport';
import type { McpServerUpsert } from '../src/shared/ipc';

const local = 'http://127.0.0.1:8000';
const http: McpServerUpsert = {
  name: 'workbench', transport: 'http', url: 'https://mcp.example/tools', enabled: true,
  managedSecrets: true, headerNames: ['session', 'Authorization'],
};
const stdio: McpServerUpsert = {
  name: 'local-tools', transport: 'stdio', command: 'ara-mcp-workbench', args: ['--stdio'],
  cwd: '/tmp', enabled: true, managedSecrets: true, envNames: ['API_KEY'], publicEnv: { MODE: 'local' },
};

function fakeDaemon(origin = local) {
  type PublicBody = Omit<McpServerUpsert, 'name' | 'envSecrets' | 'headerSecrets'> & {
    url?: string; headerNames?: string[]; envNames?: string[];
    command?: string; args?: string[]; cwd?: string; publicEnv?: Record<string, string>;
  };
  const calls: Array<{ url: string; path: string; init?: RequestInit; body: unknown }> = [];
  const configs = new Map<string, PublicBody>();
  let overlay: Record<string, { targetDigest: string; envSecrets: unknown; headerSecrets: unknown }> = {};
  let runtimeId = 'r1';
  let lastError: string | null = null;

  function list() {
    return { mcp: { servers: [...configs].map(([name, cfg]) => {
      const fields = [
        cfg.transport === 'http' ? ['http', cfg.url] : ['stdio', cfg.command, cfg.args, cfg.cwd ?? null],
        Object.entries(cfg.publicEnv ?? {}).sort(), (cfg.headerNames ?? []).map((name) => name.toLowerCase()).sort(),
        (cfg.envNames ?? []).toSorted(),
      ];
      return {
        ...cfg, name, scope: 'user', target: cfg.url ? `${cfg.url}?key=hidden-legacy-value` : `${cfg.command} secret-cli-arg`,
        targetDigest: createHash('sha256').update(JSON.stringify(fields)).digest('hex'),
        state: lastError ? 'error' : 'lazy', lastError, toolCount: 4, hasCredentials: Boolean(overlay[name]),
        superfluous: 'sensitive-daemon-metadata',
      };
    }) } };
  }

  const fetchFn: FetchLike = async (input, init) => {
    const url = String(input);
    const path = new URL(url).pathname;
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    calls.push({ url, path, body, init });
    if (path === '/health') return Response.json({ runtimeId });
    if (path === '/extensions') return Response.json(list());
    if (path === '/runtime/mcp-credentials') {
      if (body.runtimeId !== runtimeId) return Response.json({ code: 'runtime_mismatch' }, { status: 409 });
      overlay = body.servers;
      return Response.json({ ok: true, echo: body });
    }
    const name = path.split('/')[2];
    if (init?.method === 'PUT') configs.set(name, body);
    if (init?.method === 'PATCH') Object.assign(configs.get(name)!, { enabled: body.enabled });
    if (init?.method === 'DELETE') {
      configs.delete(name);
      delete overlay[name];
    }
    return Response.json({ extensions: list() });
  };
  const vault = new CredentialVault({ defaultServerUrl: origin });
  vault.updateConnection({ serverUrl: origin, token: 'daemon-auth-token' });
  return {
    mcp: new McpConnections(vault, fetchFn), vault, calls,
    get overlay() { return overlay; },
    set runtimeId(value: string) { runtimeId = value; },
    set lastError(value: string | null) { lastError = value; },
  };
}

describe('main-process MCP administration', () => {
  it('sends public HTTP settings, synchronizes the digest-bound overlay, and sanitizes results', async () => {
    const daemon = fakeDaemon();
    daemon.lastError = 'Driver response contains session-secret and api-key-secret';
    const result = await daemon.mcp.upsert({
      ...http, headerSecrets: { session: 'session-secret', Authorization: 'Bearer api-key-secret' },
    });
    const config = daemon.calls.find((call) => call.path === '/mcp/workbench');
    const credentialPut = daemon.calls.find((call) => call.path === '/runtime/mcp-credentials');
    expect(config?.body).toEqual({
      transport: 'http', url: http.url, enabled: true, managedSecrets: true, headerNames: ['session', 'Authorization'],
    });
    expect(credentialPut?.body).toEqual({
      runtimeId: 'r1', servers: { workbench: {
        targetDigest: result.servers[0].targetDigest, envSecrets: {},
        headerSecrets: { session: 'session-secret', Authorization: 'Bearer api-key-secret' },
      } },
    });
    expect(credentialPut?.init).toMatchObject({ redirect: 'error', headers: { Authorization: 'Bearer daemon-auth-token' } });
    expect(daemon.calls.some((call) => call.path === '/mcp/workbench/reconnect')).toBe(true);
    expect(result).toMatchObject({ allowStdio: true, servers: [{
      name: 'workbench', target: 'https://mcp.example/tools', hasCredentials: true, toolCount: 4, state: 'error',
    }] });
    expect(JSON.stringify(result)).not.toMatch(/session-secret|api-key-secret|hidden-legacy-value|sensitive-daemon-metadata/);
    expect(() => validateApiPath('/runtime/mcp-credentials')).toThrow();
    expect(() => validateApiPath('/mcp/workbench')).toThrow();
  });

  it('merges set, clear, and keep without copying credentials to a changed target', async () => {
    const daemon = fakeDaemon();
    await daemon.mcp.upsert({ ...http, headerSecrets: { session: 'first', Authorization: 'second' } });
    await daemon.mcp.upsert({ ...http, headerSecrets: { SESSION: 'rotated' } });
    expect(daemon.overlay.workbench.headerSecrets).toEqual({ session: 'rotated', Authorization: 'second' });
    await daemon.mcp.upsert({ ...http, headerSecrets: { Authorization: null } });
    expect(daemon.vault.getMcpSecrets('workbench')?.headerSecrets).toEqual({ session: 'rotated' });
    expect(daemon.overlay).toEqual({});
    await daemon.mcp.upsert({ ...http, headerNames: ['session'] });
    expect(daemon.overlay.workbench.headerSecrets).toEqual({ session: 'rotated' });
    await daemon.mcp.upsert({ ...http, url: 'https://other.example/tools', headerNames: ['session'] });
    expect(daemon.vault.getMcpSecrets('workbench')?.headerSecrets).toEqual({});
    expect(daemon.overlay).toEqual({});
  });

  it('gates Stdio to loopback, supports public env and secret env, and resyncs after a restart', async () => {
    const remote = fakeDaemon('https://ara.example');
    expect((await remote.mcp.list()).allowStdio).toBe(false);
    await expect(remote.mcp.upsert({ ...stdio, envSecrets: { API_KEY: 'secret' } })).rejects.toThrow('loopback');
    expect(remote.calls.every((call) => call.init?.method === 'GET')).toBe(true);

    const daemon = fakeDaemon();
    const result = await daemon.mcp.upsert({ ...stdio, envSecrets: { API_KEY: 'env-secret' } });
    expect(daemon.calls.find((call) => call.path === '/mcp/local-tools')?.body).toEqual({
      transport: 'stdio', command: 'ara-mcp-workbench', args: ['--stdio'], cwd: '/tmp', enabled: true,
      publicEnv: { MODE: 'local' }, managedSecrets: true, envNames: ['API_KEY'],
    });
    expect(JSON.stringify(result)).not.toMatch(/env-secret|secret-cli-arg/);
    daemon.runtimeId = 'r2';
    await daemon.mcp.syncCredentialsForRuntime('r2');
    expect(daemon.overlay['local-tools'].envSecrets).toEqual({ API_KEY: 'env-secret' });
    await daemon.mcp.setEnabled('local-tools', false, 'user');
    expect(daemon.calls.find((call) => call.init?.method === 'PATCH')?.body).toEqual({ enabled: false, scope: 'user' });
    await daemon.mcp.reconnect('local-tools');
    await daemon.mcp.remove('local-tools');
    expect(daemon.vault.getMcpSecrets('local-tools')).toBeNull();
    expect(daemon.overlay).toEqual({});
  });

  it('serializes connection changes with credential pushes and never exposes a daemon rejection body', async () => {
    const daemon = fakeDaemon();
    await daemon.mcp.upsert({ ...http, headerSecrets: { session: 'first', Authorization: 'second' } });
    const change = daemon.mcp.connectionChanged(() => daemon.vault.updateConnection({ serverUrl: 'https://different.example' }));
    await Promise.all([change, daemon.mcp.syncCredentialsForRuntime('r1')]);
    const request = daemon.calls.at(-1);
    expect(request?.url).toBe('https://different.example/runtime/mcp-credentials');
    expect(request?.body).toEqual({ runtimeId: 'r1', servers: {} });
    expect(request?.init?.headers).not.toHaveProperty('Authorization');
    await expect(daemon.mcp.syncCredentialsForRuntime('expired')).rejects.toThrow('HTTP 409');
  });
});
