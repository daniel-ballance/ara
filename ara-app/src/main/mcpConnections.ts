import { createHash } from 'node:crypto';
import type { McpErrorCode } from '@ara/ui/protocol/extensions';
import type {
  ApiMethod, McpConnectionList, McpConnectionMutation, McpPublicTarget, McpServerScope, McpServerSummary, McpServerUpsert,
} from '../shared/ipc';
import type { CredentialVault, McpSecretEntry } from './credentials';
import { isLoopbackServer, validateServerUrl, type FetchLike } from './transport';

const ENV_NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;
const HEADER_NAME = /^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/;
const DIGEST = /^[0-9a-f]{64}$/;

type JsonObject = Record<string, unknown>;
type SecretMap = Record<string, string | null>;

const errorDetails = {
  credentials_required: 'Add the required credentials in Connections.',
  connection_failed: 'Could not connect. Check the MCP server address or launch command.',
  timeout: 'The MCP server timed out. Check its availability.',
  http_error: 'The MCP endpoint returned an HTTP error. Check its URL and credentials.',
  tool_discovery_failed: 'Connected to the MCP server but could not list its tools.',
  error: 'MCP setup failed. Check the server configuration.',
} satisfies Record<McpErrorCode, string>;

interface McpConnection {
  origin: string;
  token: string | null;
  signal: AbortSignal;
}

class McpRequestError extends Error {
  constructor(status: number, readonly runtimeMismatch: boolean) {
    super(`Ara MCP request failed (HTTP ${status}).`);
  }
}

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

function isPublicString(value: unknown): value is string {
  return typeof value === 'string' && [...value].every((char) => {
    const code = char.charCodeAt(0);
    return code >= 32 && code !== 127;
  });
}

function stdioTarget(row: JsonObject, envNames: string[]): McpPublicTarget | undefined {
  const { command, args, cwd, publicEnv } = row;
  const env = object(publicEnv);
  if (!isPublicString(command) || !command.trim() ||
      !Array.isArray(args) || !args.every(isPublicString) ||
      (cwd != null && !isPublicString(cwd)) ||
      env !== publicEnv || Object.entries(env).some(([key, value]) =>
        !ENV_NAME.test(key) || !isPublicString(value))) return undefined;
  return { transport: 'stdio', command, args, cwd: cwd ?? undefined, publicEnv: env as Record<string, string>, envNames };
}

function targetStrings(target: McpPublicTarget): string[] {
  return target.transport === 'http' ? [target.url, ...target.headerNames] : [
    target.command, ...target.args, target.cwd ?? '', ...target.envNames, ...Object.entries(target.publicEnv).flat(),
  ];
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
    const errorCode = typeof row.errorCode === 'string' && Object.hasOwn(errorDetails, row.errorCode)
      ? row.errorCode as McpErrorCode : null;
    const envNames = names(row.envNames).filter((name) => ENV_NAME.test(name));
    return {
      name: String(row.name), scope, transport,
      target: transport === 'http' ? safeHttpTarget(target) : transport === 'stdio' ? target.split(/\s/, 1)[0] : '',
      enabled: row.enabled === true,
      state: typeof row.state === 'string' && /^(lazy|connected|ready|disabled|connecting|disconnected|error|failed|credentials_required)$/.test(row.state)
        ? row.state : 'unknown',
      toolCount: typeof row.toolCount === 'number' && row.toolCount >= 0 ? row.toolCount : null,
      errorCode,
      lastError: errorCode ? errorDetails[errorCode] : row.lastError ? errorDetails.error : null,
      managedSecrets: row.managedSecrets === true,
      headerNames: names(row.headerNames).filter((name) => HEADER_NAME.test(name)),
      envNames,
      targetDigest: typeof row.targetDigest === 'string' && DIGEST.test(row.targetDigest) ? row.targetDigest : null,
      hasCredentials: row.hasCredentials === true,
      hasLiteralCredentials: row.hasLiteralCredentials === true,
      publicTarget: transport === 'stdio' && scope === 'user' ? stdioTarget(row, envNames) : undefined,
    };
  });
}

export class McpConnections {
  private tail: Promise<unknown> = Promise.resolve();
  private controller = new AbortController();
  private removals = new Map<string, Set<string>>();

  constructor(private vault: CredentialVault, private fetchFn: FetchLike = fetch) {}

  private serialize<T>(run: (connection: McpConnection) => Promise<T>): Promise<T> {
    const { signal } = this.controller;
    const result = this.tail.then(() => {
      signal.throwIfAborted();
      return run({
        origin: validateServerUrl(this.vault.getServerUrl()),
        token: this.vault.getToken(),
        signal,
      });
    });
    this.tail = result.catch(() => undefined);
    return result;
  }

  connectionChanged(change: () => void): void {
    change();
    this.controller.abort();
    this.controller = new AbortController();
    this.tail = Promise.resolve();
  }

  private async request(
    connection: McpConnection, path: string, method: ApiMethod = 'GET', body?: unknown,
  ): Promise<JsonObject> {
    const { origin, token, signal } = connection;
    signal.throwIfAborted();
    const headers: Record<string, string> = { Accept: 'application/json' };
    if (token) headers.Authorization = `Bearer ${token}`;
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    let response: Response;
    try {
      response = await this.fetchFn(`${origin}${path}`, {
        method, headers, body: body === undefined ? undefined : JSON.stringify(body),
        redirect: 'error', signal: AbortSignal.any([signal, AbortSignal.timeout(20_000)]),
      });
    } catch {
      signal.throwIfAborted();
      throw new Error('Could not reach Ara for MCP administration.');
    }
    signal.throwIfAborted();
    const payload: unknown = await response.json().catch(() => null);
    signal.throwIfAborted();
    if (!response.ok) {
      throw new McpRequestError(response.status, response.status === 409 && object(payload).code === 'runtime_mismatch');
    }
    if (!payload || object(payload) !== payload) throw new Error('Ara returned an invalid MCP response.');
    return object(payload);
  }

  private expose(connection: McpConnection, servers: McpServerSummary[], extraSecrets: string[] = []): McpConnectionList {
    connection.signal.throwIfAborted();
    const secrets = this.vault.listMcpSecretsForOrigin(connection.origin)
      .flatMap(([, entry]) => [...Object.values(entry.headerSecrets), ...Object.values(entry.envSecrets)]);
    if (connection.token) secrets.push(connection.token);
    secrets.push(...extraSecrets);
    const containsSecret = (value: string) => secrets.some((secret) => secret && value.includes(secret));
    return {
      allowStdio: isLoopbackServer(connection.origin),
      servers: servers.filter((server) => !containsSecret(server.name)).map((server) => {
        const target = server.publicTarget ?? this.vault.getMcpPublicTarget(server.name, server.targetDigest);
        const saved = this.vault.getMcpSecrets(server.name);
        return {
          ...server,
          target: containsSecret(server.target) ? 'Redacted target' : server.target,
          headerNames: server.headerNames.filter((name) => !containsSecret(name)),
          envNames: server.envNames.filter((name) => !containsSecret(name)),
          hasCredentials: server.hasCredentials || Boolean(saved && complete(saved, server)),
          publicTarget: target && !targetStrings(target).some(containsSecret) ? target : undefined,
        };
      }),
    };
  }

  private async getServers(connection: McpConnection): Promise<McpServerSummary[]> {
    return summaries(await this.request(connection, '/extensions'));
  }

  list(): Promise<McpConnectionList> {
    return this.serialize(async (connection) => this.expose(connection, await this.getServers(connection)));
  }

  private async getRuntimeId(connection: McpConnection): Promise<string> {
    const { runtimeId } = await this.request(connection, '/health');
    if (typeof runtimeId !== 'string' || !runtimeId) throw new Error('Ara did not return a runtime ID.');
    return runtimeId;
  }

  private async push(connection: McpConnection, runtimeId?: string, configured?: McpServerSummary[]): Promise<void> {
    connection.signal.throwIfAborted();
    const pending = this.removals.get(connection.origin);
    const remove = [...pending ?? []];
    const saved = this.vault.listMcpSecretsForOrigin(connection.origin).filter(([, entry]) =>
      Object.keys(entry.envSecrets).length || Object.keys(entry.headerSecrets).length);
    if (!saved.length && !remove.length) return;

    const byName = new Map((configured ?? await this.getServers(connection)).map((server) => [server.name, server]));
    const servers = Object.fromEntries(saved.flatMap(([name, entry]) => {
      const server = byName.get(name);
      if (server?.scope !== 'user' || !complete(entry, server) || pending?.has(name) ||
          (server.transport === 'stdio' && !isLoopbackServer(connection.origin))) return [];
      const { targetDigest, envSecrets, headerSecrets } = entry;
      return [[name, { targetDigest, envSecrets, headerSecrets }]];
    }));
    if (!Object.keys(servers).length && !remove.length) return;

    // Console credentials belong to the root runtime. Hub project workers keep
    // separate runtime IDs and do not inherit this overlay.
    const result = await this.request(connection, '/runtime/mcp-credentials', 'PUT', {
      runtimeId: runtimeId ?? await this.getRuntimeId(connection), servers, ...(remove.length ? { remove } : {}),
    });
    if (result.ok !== true) throw new Error('Ara did not confirm the MCP credential update.');
    connection.signal.throwIfAborted();
    this.removals.delete(connection.origin);
    if (Object.keys(object(result.rejected)).length) {
      throw new Error('Ara rejected some MCP credentials. Check the saved target and credential names.');
    }
  }

  syncCredentialsForRuntime(runtimeId: string): Promise<void> {
    return this.serialize(async (connection) => {
      if (typeof runtimeId !== 'string' || !runtimeId) throw new Error('Invalid Ara runtime ID.');
      await this.push(connection, runtimeId);
    });
  }

  private queueRemoval(connection: McpConnection, name: string): void {
    const pending = this.removals.get(connection.origin) ?? new Set<string>();
    pending.add(name);
    this.removals.set(connection.origin, pending);
  }

  private async syncSaved(connection: McpConnection, configured: McpServerSummary[]): Promise<string | null> {
    try {
      try {
        await this.push(connection, undefined, configured);
      } catch (error) {
        if (!(error instanceof McpRequestError && error.runtimeMismatch)) throw error;
        await this.push(connection, undefined, configured);
      }
      return null;
    } catch (error) {
      connection.signal.throwIfAborted();
      const detail = error instanceof Error ? error.message : 'Could not synchronize MCP credentials.';
      return `MCP configuration and credentials were saved. Credential sync is pending. ${detail}`;
    }
  }

  private async savedResult(
    connection: McpConnection, configured: McpServerSummary[], warning: string | null, secrets: string[] = [],
  ): Promise<McpConnectionMutation> {
    let servers = configured;
    if (!warning) {
      try {
        servers = await this.getServers(connection);
      } catch {
        connection.signal.throwIfAborted();
      }
    }
    const result = this.expose(connection, servers, secrets);
    return warning ? { ...result, ok: true, syncPending: true, warning } : { ...result, ok: true };
  }

  upsert(input: McpServerUpsert): Promise<McpConnectionMutation> {
    return this.serialize(async (connection) => {
      if (!input || typeof input.enabled !== 'boolean' || typeof input.managedSecrets !== 'boolean') {
        throw new Error('Invalid MCP server settings.');
      }
      const path = serverPath(input.name);
      const target = publicTarget(input, isLoopbackServer(connection.origin));
      const headers = target.transport === 'http' ? target.headerNames : [];
      const env = target.transport === 'stdio' ? target.envNames : [];
      if ((headers.length || env.length) && !input.managedSecrets) throw new Error('Enable managed MCP credentials.');
      const headerChanges = secretChanges(input.headerSecrets, headers, true);
      const envChanges = secretChanges(input.envSecrets, env, false);
      const before = (await this.getServers(connection)).find((server) => server.name === input.name);
      if (before?.scope === 'workspace') {
        throw new Error(`MCP server "${input.name}" is already configured in this workspace.`);
      }
      connection.signal.throwIfAborted();
      const previous = this.vault.getMcpSecrets(input.name);
      const configured = summaries(await this.request(connection, path, 'PUT', {
        ...target, enabled: input.enabled, managedSecrets: input.managedSecrets,
      }));
      const updated = configured.find((server) => server.name === input.name);
      if (updated?.scope !== 'user' || !updated.targetDigest) {
        throw new Error('Ara did not return the saved MCP target. A workspace configuration may take precedence.');
      }
      const keep = previous && (previous.targetDigest === updated.targetDigest ||
        (before && previous.targetDigest === before.targetDigest && before.targetDigest === previousTargetDigest(target, before)))
        ? previous : null;
      connection.signal.throwIfAborted();
      const entry = {
        araOrigin: connection.origin, targetDigest: updated.targetDigest,
        headerSecrets: mergeSecrets(headers, normalizedHeaders(keep?.headerSecrets ?? {}), headerChanges, true),
        envSecrets: mergeSecrets(env, keep?.envSecrets ?? {}, envChanges, false),
      };
      const cleared = {
        headers: Object.keys(headerChanges).filter((key) => headerChanges[key] === null),
        env: Object.keys(envChanges).filter((key) => envChanges[key] === null),
      };
      this.vault.setMcpSecrets(input.name, entry, target, cleared);
      if (complete(entry, updated) && (headers.length || env.length)) {
        this.removals.get(connection.origin)?.delete(input.name);
      } else if (cleared.headers.length || cleared.env.length || (!input.managedSecrets && before?.managedSecrets)) {
        this.queueRemoval(connection, input.name);
      }
      const warning = await this.syncSaved(connection, configured);
      if (input.enabled && !warning) {
        try {
          await this.request(connection, `${path}/reconnect`, 'POST');
        } catch {
          // The configuration is saved. Report connection state from the daemon.
        }
      }
      const changes = [...Object.values(headerChanges), ...Object.values(envChanges),
        ...Object.values(previous?.headerSecrets ?? {}), ...Object.values(previous?.envSecrets ?? {})]
        .filter((value): value is string => value !== null);
      return this.savedResult(connection, configured, warning, changes);
    });
  }

  remove(name: string): Promise<McpConnectionMutation> {
    return this.serialize(async (connection) => {
      const secrets = this.vault.getMcpSecrets(name);
      const configured = summaries(await this.request(connection, serverPath(name), 'DELETE'));
      connection.signal.throwIfAborted();
      this.vault.deleteMcpSecrets(name);
      this.queueRemoval(connection, name);
      const warning = await this.syncSaved(connection, configured);
      const redacted = secrets ? [...Object.values(secrets.envSecrets), ...Object.values(secrets.headerSecrets)] : [];
      return this.savedResult(connection, configured, warning, redacted);
    });
  }

  setEnabled(name: string, enabled: boolean, scope?: McpServerScope): Promise<McpConnectionMutation> {
    return this.serialize(async (connection) => {
      if (typeof enabled !== 'boolean' || (scope !== undefined && scope !== 'user' && scope !== 'workspace')) {
        throw new Error('Invalid MCP toggle.');
      }
      const path = serverPath(name);
      this.guardStdio(connection, await this.getServers(connection), enabled, name);
      const configured = summaries(await this.request(connection, path, 'PATCH', { enabled, scope }));
      return this.savedResult(connection, configured, await this.syncSaved(connection, configured));
    });
  }

  reconnect(name?: string): Promise<McpConnectionList> {
    return this.serialize(async (connection) => {
      const path = name === undefined ? '/mcp/reconnect' : `${serverPath(name)}/reconnect`;
      this.guardStdio(connection, await this.getServers(connection), true, name);
      await this.request(connection, path, 'POST');
      return this.expose(connection, await this.getServers(connection));
    });
  }

  private guardStdio(connection: McpConnection, servers: McpServerSummary[], starting: boolean, name?: string): void {
    if (starting && !isLoopbackServer(connection.origin) && servers.some((server) =>
      server.transport === 'stdio' && (name === undefined ? server.enabled : server.name === name))) {
      throw new Error('Stdio MCP servers require a loopback Ara connection.');
    }
  }
}
