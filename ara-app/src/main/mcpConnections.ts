import { createHash } from 'node:crypto';
import type {
  ApiMethod, McpConnectionList, McpPublicTarget, McpServerScope, McpServerSummary, McpServerUpsert,
} from '../shared/ipc';
import type { CredentialVault, McpSecretEntry } from './credentials';
import { isLoopbackServer, validateServerUrl, type FetchLike } from './transport';

const ENV_NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;
const HEADER_NAME = /^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/;
const DIGEST = /^[0-9a-f]{64}$/;

type JsonObject = Record<string, unknown>;
type SecretMap = Record<string, string | null>;

function object(value: unknown): JsonObject {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as JsonObject : {};
}

function names(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((name): name is string => typeof name === 'string') : [];
}

function validName(name: unknown): name is string {
  return typeof name === 'string' && name.length > 0 && name.length <= 128 && name !== '.' &&
    !name.includes('..') && !/[\s/\\]/.test(name) && [...name].every((char) => char.charCodeAt(0) >= 32);
}

function serverPath(name: string): string {
  if (!validName(name)) throw new Error('Invalid MCP server name.');
  return `/mcp/${encodeURIComponent(name)}`;
}

function safeHttpTarget(raw: string): string {
  try {
    const url = new URL(raw);
    if (url.protocol === 'http:' || url.protocol === 'https:') return `${url.origin}${url.pathname}`;
  } catch {
    // Invalid targets get an empty display value.
  }
  return '';
}

function declaredNames(value: unknown, pattern: RegExp, key: (name: string) => string): string[] {
  const result = names(value);
  if (!Array.isArray(value) || result.length !== value.length ||
      new Set(result.map(key)).size !== result.length || result.some((name) => !pattern.test(name))) {
    throw new Error('Invalid or duplicate MCP credential names.');
  }
  return result;
}

function publicTarget(input: McpServerUpsert, allowStdio: boolean): McpPublicTarget {
  if (input.transport === 'http') {
    const { url } = input;
    if (typeof url !== 'string' || !/^https?:\/\//i.test(url) || /[\s?#\\]/.test(url) || [...url].some((char) => char.charCodeAt(0) < 32) ||
        !safeHttpTarget(url) || new URL(url).username || new URL(url).password || new URL(url).port === '0') {
      throw new Error('Use an HTTP(S) MCP URL without credentials, query parameters, or a fragment.');
    }
    return { transport: 'http', url, headerNames: declaredNames(input.headerNames, HEADER_NAME, (name) => name.toLowerCase()) };
  }
  if (input.transport !== 'stdio') throw new Error('Invalid MCP transport.');
  if (!allowStdio) throw new Error('Stdio MCP servers require a loopback Ara connection.');
  const { command, args, cwd, publicEnv } = input;
  if (typeof command !== 'string' || !command.trim() || command.includes('\0') ||
      !Array.isArray(args) || args.some((arg) => typeof arg !== 'string' || arg.includes('\0')) ||
      (cwd !== undefined && (typeof cwd !== 'string' || cwd.includes('\0'))) ||
      !publicEnv || typeof publicEnv !== 'object' || Array.isArray(publicEnv) ||
      Object.entries(publicEnv).some(([key, value]) => !ENV_NAME.test(key) || typeof value !== 'string' || value.includes('\0'))) {
    throw new Error('Invalid MCP command, arguments, or public environment.');
  }
  const envNames = declaredNames(input.envNames, ENV_NAME, (name) => name);
  if (envNames.some((name) => Object.hasOwn(publicEnv, name))) {
    throw new Error('An MCP variable cannot be both public and secret.');
  }
  return { transport: 'stdio', command, args, cwd, publicEnv, envNames };
}

function secretChanges(value: unknown, declared: string[], header: boolean): SecretMap {
  if (value !== undefined && object(value) !== value) throw new Error('Invalid MCP credentials.');
  const allowed = declared.map((name) => header ? name.toLowerCase() : name);
  const changes = Object.entries(object(value)).map(([name, secret]) => {
    const key = header ? name.toLowerCase() : name;
    if (!allowed.includes(key) || (secret !== null &&
        (typeof secret !== 'string' || !secret || (header ? /[\r\n\0]/ : /\0/).test(secret)))) {
      throw new Error('Invalid MCP credential changes.');
    }
    return [key, secret] as const;
  });
  if (new Set(changes.map(([key]) => key)).size !== changes.length) throw new Error('Duplicate MCP credentials.');
  return Object.fromEntries(changes);
}

function mergeSecrets(declared: string[], previous: Record<string, string>, changes: SecretMap, header: boolean) {
  return Object.fromEntries(declared.flatMap((name) => {
    const key = header ? name.toLowerCase() : name;
    const value = Object.hasOwn(changes, key) ? changes[key] : Object.hasOwn(previous, key) ? previous[key] : null;
    return value ? [[name, value]] : [];
  }));
}

function normalizedHeaders(secrets: Record<string, string>) {
  return Object.fromEntries(Object.entries(secrets).map(([name, value]) => [name.toLowerCase(), value]));
}

function complete(secrets: McpSecretEntry, server: McpServerSummary): boolean {
  const headers = normalizedHeaders(secrets.headerSecrets);
  return server.managedSecrets && secrets.targetDigest === server.targetDigest &&
    Object.keys(headers).length === server.headerNames.length &&
    server.headerNames.every((name) => Object.hasOwn(headers, name.toLowerCase())) &&
    Object.keys(secrets.envSecrets).length === server.envNames.length &&
    server.envNames.every((name) => Object.hasOwn(secrets.envSecrets, name));
}

// Recompute Wave 1's digest with the previous names to distinguish a name edit from a new target.
function previousTargetDigest(target: McpPublicTarget, previous: McpServerSummary): string {
  let identity: unknown[];
  let env: Array<[string, string]> = [];
  if (target.transport === 'http') {
    const [, scheme, authority, path] = /^(https?):\/\/([^/]+)(.*)$/i.exec(target.url) ?? [];
    identity = ['http', `${scheme.toLowerCase()}://${authority.toLowerCase()}${path || '/'}`];
  } else {
    identity = ['stdio', target.command, target.args, target.cwd ?? null];
    env = Object.keys(target.publicEnv).sort().map((key) => [key, target.publicEnv[key]]);
  }
  const fields = [identity, env, previous.headerNames.map((name) => name.toLowerCase()).sort(), [...previous.envNames].sort()];
  return createHash('sha256').update(JSON.stringify(fields)).digest('hex');
}

function summaries(payload: unknown): McpServerSummary[] {
  const root = object(payload);
  const raw = object(object(root.extensions ?? root).mcp).servers;
  if (!Array.isArray(raw)) throw new Error('Ara did not return an MCP server list.');
  return raw.map(object).filter((row) => validName(row.name)).map((row) => {
    const transport = row.transport === 'http' || row.transport === 'stdio' || row.transport === 'in_process'
      ? row.transport : 'unknown';
    const scope = row.scope === 'user' || row.scope === 'workspace' ? row.scope : 'runtime';
    const target = typeof row.target === 'string' ? row.target : '';
    return {
      name: String(row.name), scope, transport,
      target: transport === 'http' ? safeHttpTarget(target) : transport === 'stdio' ? target.split(/\s/, 1)[0] : '',
      enabled: row.enabled === true,
      state: typeof row.state === 'string' && /^(lazy|connected|ready|disabled|connecting|disconnected|error|failed|credentials_required)$/.test(row.state)
        ? row.state : 'unknown',
      toolCount: typeof row.toolCount === 'number' && row.toolCount >= 0 ? row.toolCount : null,
      lastError: row.lastError ? 'MCP connection failed. Check the server configuration and credentials.' : null,
      managedSecrets: row.managedSecrets === true,
      headerNames: names(row.headerNames).filter((name) => HEADER_NAME.test(name)),
      envNames: names(row.envNames).filter((name) => ENV_NAME.test(name)),
      targetDigest: typeof row.targetDigest === 'string' && DIGEST.test(row.targetDigest) ? row.targetDigest : null,
      hasCredentials: row.hasCredentials === true,
    };
  });
}

export class McpConnections {
  private tail: Promise<unknown> = Promise.resolve();

  constructor(private vault: CredentialVault, private fetchFn: FetchLike = fetch) {}

  private serialize<T>(run: () => Promise<T>): Promise<T> {
    const result = this.tail.then(run);
    this.tail = result.catch(() => undefined);
    return result;
  }

  private get origin(): string {
    return validateServerUrl(this.vault.getServerUrl());
  }

  private get allowStdio(): boolean {
    return isLoopbackServer(this.origin);
  }

  private async request(path: string, method: ApiMethod = 'GET', body?: unknown): Promise<JsonObject> {
    const headers: Record<string, string> = { Accept: 'application/json' };
    const token = this.vault.getToken();
    if (token) headers.Authorization = `Bearer ${token}`;
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    let response: Response;
    try {
      response = await this.fetchFn(`${this.origin}${path}`, {
        method, headers, body: body === undefined ? undefined : JSON.stringify(body),
        redirect: 'error', signal: AbortSignal.timeout(20_000),
      });
    } catch {
      throw new Error('Could not reach Ara for MCP administration.');
    }
    if (!response.ok) throw new Error(`Ara MCP request failed (HTTP ${response.status}).`);
    try {
      return object(await response.json());
    } catch {
      throw new Error('Ara returned an invalid MCP response.');
    }
  }

  private expose(servers: McpServerSummary[], extraSecrets: string[] = []): McpConnectionList {
    const secrets = this.vault.listMcpSecretsForOrigin(this.origin)
      .flatMap(([, entry]) => [...Object.values(entry.headerSecrets), ...Object.values(entry.envSecrets)]);
    const token = this.vault.getToken();
    if (token) secrets.push(token);
    secrets.push(...extraSecrets);
    const containsSecret = (value: string) => secrets.some((secret) => secret && value.includes(secret));
    return {
      allowStdio: this.allowStdio,
      servers: servers.filter((server) => !containsSecret(server.name)).map((server) => {
        const target = this.vault.getMcpPublicTarget(server.name, server.targetDigest);
        const saved = this.vault.getMcpSecrets(server.name);
        return {
          ...server,
          target: containsSecret(server.target) ? 'Redacted target' : server.target,
          headerNames: server.headerNames.filter((name) => !containsSecret(name)),
          envNames: server.envNames.filter((name) => !containsSecret(name)),
          hasCredentials: server.hasCredentials || Boolean(saved && complete(saved, server)),
          publicTarget: target && !containsSecret(JSON.stringify(target)) ? target : undefined,
        };
      }),
    };
  }

  private async getServers(): Promise<McpServerSummary[]> {
    return summaries(await this.request('/extensions'));
  }

  list(): Promise<McpConnectionList> {
    return this.serialize(async () => this.expose(await this.getServers()));
  }

  private async getRuntimeId(): Promise<string> {
    const { runtimeId } = await this.request('/health');
    if (typeof runtimeId !== 'string' || !runtimeId) throw new Error('Ara did not return a runtime ID.');
    return runtimeId;
  }

  private async push(runtimeId: string, configured: McpServerSummary[]): Promise<void> {
    const byName = new Map(configured.map((server) => [server.name, server]));
    const servers = Object.fromEntries(this.vault.listMcpSecretsForOrigin(this.origin).flatMap(([name, entry]) => {
      const server = byName.get(name);
      if (!server || !complete(entry, server) || (server.transport === 'stdio' && !this.allowStdio)) return [];
      const { targetDigest, envSecrets, headerSecrets } = entry;
      return [[name, { targetDigest, envSecrets, headerSecrets }]];
    }));
    await this.request('/runtime/mcp-credentials', 'PUT', { runtimeId, servers });
  }

  syncCredentialsForRuntime(runtimeId: string): Promise<void> {
    return this.serialize(async () => {
      if (typeof runtimeId !== 'string' || !runtimeId) throw new Error('Invalid Ara runtime ID.');
      await this.push(runtimeId, await this.getServers());
    });
  }

  connectionChanged(change?: () => void): Promise<void> {
    return this.serialize(async () => {
      change?.();
      try {
        await this.push(await this.getRuntimeId(), await this.getServers());
      } catch {
        // Renderer reconciliation retries when the daemon is reachable.
      }
    });
  }

  upsert(input: McpServerUpsert): Promise<McpConnectionList> {
    return this.serialize(async () => {
      if (!input || typeof input.enabled !== 'boolean' || typeof input.managedSecrets !== 'boolean') {
        throw new Error('Invalid MCP server settings.');
      }
      const path = serverPath(input.name);
      const target = publicTarget(input, this.allowStdio);
      const headers = target.transport === 'http' ? target.headerNames : [];
      const env = target.transport === 'stdio' ? target.envNames : [];
      if ((headers.length || env.length) && !input.managedSecrets) throw new Error('Enable managed MCP credentials.');
      const headerChanges = secretChanges(input.headerSecrets, headers, true);
      const envChanges = secretChanges(input.envSecrets, env, false);
      const previous = this.vault.getMcpSecrets(input.name);
      const before = previous && (await this.getServers()).find((server) => server.name === input.name);
      const runtimeId = await this.getRuntimeId();
      const configured = summaries(await this.request(path, 'PUT', {
        ...target, enabled: input.enabled, managedSecrets: input.managedSecrets,
      }));
      const updated = configured.find((server) => server.name === input.name);
      if (updated?.scope !== 'user' || !updated.targetDigest) {
        throw new Error('Ara did not return the saved MCP target. A workspace configuration may take precedence.');
      }
      const keep = previous && (previous.targetDigest === updated.targetDigest ||
        (before && previous.targetDigest === before.targetDigest && before.targetDigest === previousTargetDigest(target, before)))
        ? previous : null;
      this.vault.setMcpSecrets(input.name, {
        araOrigin: this.origin, targetDigest: updated.targetDigest,
        headerSecrets: mergeSecrets(headers, normalizedHeaders(keep?.headerSecrets ?? {}), headerChanges, true),
        envSecrets: mergeSecrets(env, keep?.envSecrets ?? {}, envChanges, false),
      }, target, {
        headers: Object.keys(headerChanges).filter((key) => headerChanges[key] === null),
        env: Object.keys(envChanges).filter((key) => envChanges[key] === null),
      });
      await this.push(runtimeId, configured);
      if (input.enabled) {
        try {
          await this.request(`${path}/reconnect`, 'POST');
        } catch {
          // The configuration is saved. Report connection state from the daemon.
        }
      }
      const changes = [...Object.values(headerChanges), ...Object.values(envChanges),
        ...Object.values(previous?.headerSecrets ?? {}), ...Object.values(previous?.envSecrets ?? {})]
        .filter((value): value is string => value !== null);
      return this.expose(await this.getServers(), changes);
    });
  }

  remove(name: string): Promise<McpConnectionList> {
    return this.serialize(async () => {
      const runtimeId = await this.getRuntimeId();
      const secrets = this.vault.getMcpSecrets(name);
      const configured = summaries(await this.request(serverPath(name), 'DELETE'));
      this.vault.deleteMcpSecrets(name);
      await this.push(runtimeId, configured);
      return this.expose(await this.getServers(), secrets ? [...Object.values(secrets.envSecrets), ...Object.values(secrets.headerSecrets)] : []);
    });
  }

  setEnabled(name: string, enabled: boolean, scope?: McpServerScope): Promise<McpConnectionList> {
    return this.serialize(async () => {
      if (typeof enabled !== 'boolean' || (scope !== undefined && scope !== 'user' && scope !== 'workspace')) {
        throw new Error('Invalid MCP toggle.');
      }
      const path = serverPath(name);
      this.guardStdio(await this.getServers(), enabled, name);
      const runtimeId = await this.getRuntimeId();
      const configured = summaries(await this.request(path, 'PATCH', { enabled, scope }));
      await this.push(runtimeId, configured);
      return this.expose(await this.getServers());
    });
  }

  reconnect(name?: string): Promise<McpConnectionList> {
    return this.serialize(async () => {
      const path = name === undefined ? '/mcp/reconnect' : `${serverPath(name)}/reconnect`;
      this.guardStdio(await this.getServers(), true, name);
      await this.request(path, 'POST');
      return this.expose(await this.getServers());
    });
  }

  private guardStdio(servers: McpServerSummary[], starting: boolean, name?: string): void {
    if (starting && !this.allowStdio && servers.some((server) =>
      server.transport === 'stdio' && (name === undefined ? server.enabled : server.name === name))) {
      throw new Error('Stdio MCP servers require a loopback Ara connection.');
    }
  }
}
