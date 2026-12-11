import type { A2UIComponentDef, A2UISurfaceState } from '../a2ui';
import type { ToolConfirmationPayload } from '../types';
import { HttpStatusError, request, requireAuthorization, requireSuccess, type AGUIRequestOptions } from './http';

export interface ResolvedIdentity {
  userId: string;
  displayName: string;
  role: 'admin' | 'member';
  uiPreset: 'workbench' | 'consumer';
  source: 'tailscale' | 'header' | 'slack' | 'default';
  tailscaleLogin?: string | null;
}

interface BotSlackSummary {
  enabled: boolean;
  channelIds: string[];
  allowedSlackUserIds: string[];
  dmEnabled: boolean;
  flatDmTimeline: boolean;
  allowChannels: boolean;
  requireMentionInChannels: boolean;
  hasBotToken: boolean;
  hasAppToken: boolean;
}

export interface BotProfile {
  id: string;
  handle: string;
  displayName: string;
  kind: 'personal' | 'specialist';
  ownerUserId?: string | null;
  memberUserIds: string[];
  agent: string;
  model?: string | null;
  color: string;
  avatar: string;
  description: string;
  homeThreadId: string;
  defaultBoardId: string;
  baseUrl: string;
  projectId: string;
  routineCount: number;
  wakePolicy: {
    mode: 'auto' | 'manual' | 'disabled';
    maxHops: number;
    maxWakesPerWindow: number;
    windowSeconds: number;
  };
  slack: BotSlackSummary;
}

export interface BotTemplate {
  id: string;
  displayName: string;
  kind: 'personal' | 'specialist';
  defaultHandle: string;
  color: string;
  description: string;
  defaultBoardId: string;
}

export interface BotRoutine {
  id: string;
  botId: string;
  name: string;
  prompt: string;
  cron?: string | null;
  intervalSeconds?: number | null;
  timezone: string;
  enabled: boolean;
  postToSlackChannel?: string | null;
  lastOutcome?: string | null;
}

export interface PeerWakeAudit {
  id: string;
  senderHandle: string;
  recipientHandle: string;
  deliveryStatus: string;
  hopCount: number;
  wokeRecipient: boolean;
  wakeDecision: string;
  preview: string;
  ts: number;
}

export interface SlackBridgeStatus {
  botId: string;
  handle: string;
  displayName: string;
  enabled: boolean;
  hasTokens: boolean;
  channels: string[];
  socket: {
    state: string;
    botUserId?: string | null;
    teamName?: string | null;
    lastError?: string | null;
  };
}

export interface BotBoardTarget {
  botId: string;
  boardId: string | null;
}

export interface NormalizedBoardTile {
  id: string;
  title: string;
  surface: A2UISurfaceState;
}

/** Parse Slack deep-links such as `/?bot=meals&board=groceries`. */
export function parseBotBoardUrl(search: string): BotBoardTarget | null {
  const params = new URLSearchParams(search);
  const botId = (params.get('bot') ?? '').trim();
  if (!botId) return null;
  const boardId = (params.get('board') ?? '').trim() || null;
  return { botId, boardId };
}

function asRecord(v: unknown): Record<string, unknown> | null {
  return v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

function normalizeComponents(raw: unknown): Record<string, A2UIComponentDef> {
  if (Array.isArray(raw)) {
    const out: Record<string, A2UIComponentDef> = {};
    for (let i = 0; i < raw.length; i += 1) {
      const item = asRecord(raw[i]);
      if (!item) continue;
      const id = typeof item.id === 'string' && item.id ? item.id : i === 0 ? 'root' : `c-${i}`;
      out[id] = item as unknown as A2UIComponentDef;
    }
    return out;
  }
  const map = asRecord(raw);
  if (!map) return {};
  const out: Record<string, A2UIComponentDef> = {};
  for (const [k, v] of Object.entries(map)) {
    const rec = asRecord(v);
    if (rec) out[k] = rec as unknown as A2UIComponentDef;
  }
  return out;
}

/** Unwrap `/modules/{id}/surfaces` or `/threads/{id}/surfaces` projections into A2UISurfaceState tiles. */
export function projectionToSurfaces(raw: unknown): NormalizedBoardTile[] {
  const top = asRecord(raw);
  if (!top) return [];
  const inner = asRecord(top.surfaces) ?? top;
  const rawList: unknown[] = Array.isArray(inner.tiles)
    ? inner.tiles
    : Array.isArray(inner.surfaces)
      ? inner.surfaces
      : Array.isArray(top.surfaces)
        ? top.surfaces
        : [];
  const tiles: NormalizedBoardTile[] = [];
  for (let idx = 0; idx < rawList.length; idx += 1) {
    const entry = asRecord(rawList[idx]);
    if (!entry) continue;
    const payload = asRecord(entry.payload) ?? entry;
    const surfaceObj = asRecord(payload.surface) ?? payload;
    const components = normalizeComponents(surfaceObj.components);
    if (Object.keys(components).length === 0) continue;
    if (!components.root) {
      const firstId = Object.keys(components)[0];
      if (firstId) components.root = components[firstId];
    }
    const surfaceId = String(surfaceObj.surfaceId ?? entry.surfaceId ?? entry.id ?? `surface-${idx}`);
    const title = String(entry.title ?? payload.title ?? surfaceObj.title ?? surfaceId);
    const dataModel = asRecord(surfaceObj.dataModel) ?? {};
    tiles.push({
      id: String(entry.instanceId ?? entry.id ?? surfaceId),
      title,
      surface: {
        surfaceId,
        catalogId: String(surfaceObj.catalogId ?? 'ara:standard'),
        sendDataModel: true,
        components,
        dataModel,
        deleted: false,
      },
    });
  }
  return tiles;
}

async function jsonRequest<T>(
  opts: AGUIRequestOptions,
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const resp = await request(opts, path, {
    ...init,
    headers: init.body ? { 'Content-Type': 'application/json' } : undefined,
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as T;
}

export async function fetchBotsList(
  opts: AGUIRequestOptions,
): Promise<{ identity: ResolvedIdentity; bots: BotProfile[] }> {
  return jsonRequest(opts, '/bots');
}

export async function fetchBotTemplates(opts: AGUIRequestOptions): Promise<BotTemplate[]> {
  const data = await jsonRequest<{ templates: BotTemplate[] }>(opts, '/bots/templates');
  return data.templates;
}

export async function createBotProfile(
  opts: AGUIRequestOptions,
  body: { handle: string; displayName?: string; template?: string; ownerUserId?: string; model?: string },
): Promise<BotProfile> {
  const data = await jsonRequest<{ bot: BotProfile }>(opts, '/bots', {
    method: 'POST',
    body: JSON.stringify(body),
  });
  return data.bot;
}

export async function fetchBotDetail(
  opts: AGUIRequestOptions,
  botId: string,
): Promise<{ bot: BotProfile; soul: string; routines: BotRoutine[]; peers: string[] }> {
  return jsonRequest(opts, `/bots/${encodeURIComponent(botId)}`);
}

export async function saveBotSoul(opts: AGUIRequestOptions, botId: string, markdown: string): Promise<void> {
  await jsonRequest(opts, `/bots/${encodeURIComponent(botId)}/soul`, {
    method: 'PUT',
    body: JSON.stringify({ markdown }),
  });
}

export async function addBotRoutine(
  opts: AGUIRequestOptions,
  botId: string,
  body: { name: string; prompt: string; cron?: string; timezone?: string; postToSlackChannel?: string },
): Promise<BotRoutine> {
  const data = await jsonRequest<{ routine: BotRoutine }>(opts, `/bots/${encodeURIComponent(botId)}/routines`, {
    method: 'POST',
    body: JSON.stringify(body),
  });
  return data.routine;
}

export async function toggleBotRoutine(
  opts: AGUIRequestOptions,
  botId: string,
  routineId: string,
  enabled: boolean,
): Promise<BotRoutine> {
  const data = await jsonRequest<{ routine: BotRoutine }>(
    opts,
    `/bots/${encodeURIComponent(botId)}/routines/${encodeURIComponent(routineId)}`,
    { method: 'PATCH', body: JSON.stringify({ enabled }) },
  );
  return data.routine;
}

export async function configureBotSlack(
  opts: AGUIRequestOptions,
  botId: string,
  body: {
    enabled?: boolean;
    botToken?: string;
    appToken?: string;
    channelIds?: string[];
    allowedSlackUserIds?: string[];
    flatDmTimeline?: boolean;
  },
): Promise<BotProfile> {
  const data = await jsonRequest<{ bot: BotProfile }>(opts, `/bots/${encodeURIComponent(botId)}/slack`, {
    method: 'PUT',
    body: JSON.stringify(body),
  });
  return data.bot;
}

export async function fetchSlackManifest(
  opts: AGUIRequestOptions,
  botId: string,
): Promise<Record<string, unknown>> {
  const data = await jsonRequest<{ manifest: Record<string, unknown> }>(
    opts,
    `/bots/${encodeURIComponent(botId)}/slack/manifest`,
  );
  return data.manifest;
}

export async function reconnectBotSlack(opts: AGUIRequestOptions, botId: string): Promise<void> {
  await jsonRequest(opts, `/bots/${encodeURIComponent(botId)}/slack/reconnect`, { method: 'POST' });
}

export async function fetchSlackStatus(opts: AGUIRequestOptions): Promise<SlackBridgeStatus[]> {
  const data = await jsonRequest<{ bridges: SlackBridgeStatus[] }>(opts, '/slack/status');
  return data.bridges;
}

export async function fetchPeerActivity(opts: AGUIRequestOptions): Promise<PeerWakeAudit[]> {
  const data = await jsonRequest<{ activity: PeerWakeAudit[] }>(opts, '/peers/activity');
  return data.activity;
}

export async function fetchBotBoardSurfaces(
  opts: AGUIRequestOptions,
  botBaseUrl: string,
  boardId: string,
): Promise<{ scope: 'modules' | 'threads'; tiles: NormalizedBoardTile[] }> {
  const cleanBase = botBaseUrl.replace(/\/+$/, '');
  const enc = encodeURIComponent(boardId);
  try {
    const data = await jsonRequest<unknown>(opts, `${cleanBase}/modules/${enc}/surfaces`);
    const tiles = projectionToSurfaces(data);
    if (tiles.length > 0) return { scope: 'modules', tiles };
  } catch (err) {
    if (!(err instanceof HttpStatusError && err.status === 404)) throw err;
  }
  const data = await jsonRequest<unknown>(opts, `${cleanBase}/threads/${enc}/surfaces`);
  return { scope: 'threads', tiles: projectionToSurfaces(data) };
}

export async function dispatchBotBoardAction(
  opts: AGUIRequestOptions,
  botBaseUrl: string,
  boardId: string,
  scope: 'modules' | 'threads',
  body: {
    surfaceId: string;
    instanceId: string;
    actionId: string;
    sourceComponentId?: string;
    payload?: Record<string, unknown>;
    dataModel?: Record<string, unknown>;
  },
  approval?: ToolConfirmationPayload,
): Promise<ToolConfirmationPayload | null> {
  const base = botBaseUrl.replace(/\/+$/, '');
  const path = `${base}/${scope}/${encodeURIComponent(boardId)}/surface-action`;
  // Only the server's frozen arguments may be used when redeeming a challenge.
  const requestBody = approval ? {
    surfaceId: body.surfaceId, instanceId: body.instanceId, actionId: body.actionId,
    sourceComponentId: body.sourceComponentId, confirmed: true,
    confirmationToken: approval.confirmationToken, planDigest: approval.planDigest,
  } : body;
  const result = await jsonRequest<{
    ok: boolean; code?: string; confirmation?: ToolConfirmationPayload; detail?: string; error?: string;
  }>(opts, path, {
    method: 'POST',
    body: JSON.stringify({ ...requestBody, startRun: false }),
  });
  if (result.ok === true) return null;
  if (!approval && result.code === 'confirmation_required' && result.confirmation?.confirmationToken) {
    return result.confirmation;
  }
  throw new Error(result.detail || result.error || result.code || 'Board action failed.');
}
