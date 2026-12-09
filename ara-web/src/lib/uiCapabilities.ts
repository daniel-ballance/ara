import {
  A2UI_CLIENT_FUNCTIONS,
  WEB_BUILTIN_COMPONENTS,
  buildClientCapabilities,
  type ClientUICapabilitiesPayload,
} from '@ara/ui/catalog';
import { type AGUIRequestOptions, request, requireAuthorization } from './api/http';
import type { CustomizationManager } from './customizations.svelte';

const syncedHashes = new Map<string, string>();

export function buildWebCapabilities(
  clientId: string,
  customizations: Pick<CustomizationManager, 'listCustomComponentNames' | 'listCustomComponentSpecs'>,
): ClientUICapabilitiesPayload {
  return buildClientCapabilities({
    clientId,
    clientKind: 'web',
    components: [...WEB_BUILTIN_COMPONENTS, ...customizations.listCustomComponentNames()],
    componentSpecs: customizations.listCustomComponentSpecs(),
    functions: A2UI_CLIENT_FUNCTIONS,
    features: {
      markdown: true,
      remoteMedia: true,
      canvas: true,
    },
  });
}

async function putUiCapabilities(
  opts: AGUIRequestOptions,
  payload: ClientUICapabilitiesPayload,
  signal?: AbortSignal,
): Promise<boolean> {
  const resp = await request(opts, '/ui/capabilities', {
    method: 'PUT',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(payload),
    signal,
  });
  requireAuthorization(resp);
  if (resp.status === 404 || resp.status === 405) return false;
  return resp.ok;
}

export async function syncWebCapabilities(
  opts: AGUIRequestOptions,
  clientId: string,
  customizations: Pick<CustomizationManager, 'listCustomComponentNames' | 'listCustomComponentSpecs'>,
  options?: { force?: boolean; signal?: AbortSignal },
): Promise<void> {
  const payload = buildWebCapabilities(clientId, customizations);
  const key = `${opts.baseUrl ?? ''}::${clientId}`;
  if (!options?.force && syncedHashes.get(key) === payload.catalogHash) {
    return;
  }
  const ok = await putUiCapabilities(opts, payload, options?.signal);
  if (ok) {
    syncedHashes.set(key, payload.catalogHash);
  }
}

export function resetSyncedWebCapabilities(): void {
  syncedHashes.clear();
}
