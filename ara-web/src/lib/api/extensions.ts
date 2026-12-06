import type { CommandSpec, ExtensionsSnapshot, PluginLoadError, PluginSummary, StatusChip } from '../types';
import { type AGUIRequestOptions, request, requireAuthorization, requireSuccess } from './http';

export async function reloadPlugins(opts: AGUIRequestOptions): Promise<Record<string, unknown>> {
  const resp = await request(opts, '/reload', {
    method: 'POST',
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
  return (await resp.json()) as Record<string, unknown>;
}

export interface ExtensionsMutationResponse {
  ok: boolean;
  warning?: string | null;
  error?: string | null;
  revoked?: boolean;
  reload?: {
    plugins?: PluginSummary[];
    errors?: PluginLoadError[];
    untrusted_workspace?: boolean;
    untrusted_items?: string[];
  };
  commands?: CommandSpec[];
  statusChips?: StatusChip[];
  extensions: ExtensionsSnapshot;
}

export async function fetchExtensions(
  opts: AGUIRequestOptions,
  signal?: AbortSignal,
): Promise<ExtensionsSnapshot> {
  const resp = await request(opts, '/extensions', {
    headers: { Accept: 'application/json' },
    signal,
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as ExtensionsSnapshot;
}

export async function setPluginEnabled(
  opts: AGUIRequestOptions,
  name: string,
  enabled: boolean,
  scope: 'user' | 'workspace' = 'user',
): Promise<ExtensionsMutationResponse> {
  const resp = await request(opts, `/plugins/${encodeURIComponent(name)}`, {
    method: 'PATCH',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify({ enabled, scope }),
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as ExtensionsMutationResponse;
}

export async function setMcpServerEnabled(
  opts: AGUIRequestOptions,
  name: string,
  enabled: boolean,
  scope?: 'user' | 'workspace',
): Promise<ExtensionsMutationResponse> {
  const resp = await request(opts, `/mcp/${encodeURIComponent(name)}`, {
    method: 'PATCH',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(scope ? { enabled, scope } : { enabled }),
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as ExtensionsMutationResponse;
}

export async function connectMcpServer(
  opts: AGUIRequestOptions,
  name: string,
  reconnect = false,
): Promise<ExtensionsMutationResponse> {
  const action = reconnect ? 'reconnect' : 'connect';
  const resp = await request(opts, `/mcp/${encodeURIComponent(name)}/${action}`, {
    method: 'POST',
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as ExtensionsMutationResponse;
}

export async function reconnectAllMcpServers(
  opts: AGUIRequestOptions,
): Promise<ExtensionsMutationResponse> {
  const resp = await request(opts, '/mcp/reconnect', {
    method: 'POST',
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as ExtensionsMutationResponse;
}

export async function approveWorkspaceTrust(
  opts: AGUIRequestOptions,
  scope: 'workspace' | 'mcp' = 'workspace',
): Promise<ExtensionsMutationResponse> {
  const resp = await request(opts, '/trust', {
    method: 'POST',
    headers: {
    'Content-Type': 'application/json',
    Accept: 'application/json',
    },
    body: JSON.stringify({ scope }),
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as ExtensionsMutationResponse;
}

export async function revokeWorkspaceTrust(
  opts: AGUIRequestOptions,
): Promise<ExtensionsMutationResponse> {
  const resp = await request(opts, '/trust', {
    method: 'DELETE',
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as ExtensionsMutationResponse;
}

export async function fetchCustomizations(
  opts: AGUIRequestOptions,
  signal?: AbortSignal,
): Promise<import('../types').CustomizationsManifest> {
  const resp = await request(opts, '/customizations', {
    method: 'GET',
    headers: { Accept: 'application/json' },
    signal,
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as import('../types').CustomizationsManifest;
}

export async function fetchCustomizationAsset(
  opts: AGUIRequestOptions,
  assetPath: string,
  signal?: AbortSignal,
): Promise<string> {
  const resp = await request(opts, assetPath, {
    method: 'GET',
    signal,
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return await resp.text();
}
