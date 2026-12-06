import type { AgentChoice, AddProjectInput, DirectoryListing, HealthResponse, ModelChoice, PermissionMode, ProjectInfo, ReasoningEffort } from '../types';
import { type AGUIRequestOptions, request, requireAuthorization, requireSuccess } from './http';
import { contextRequest } from './context';

export async function fetchHealth(
  opts: AGUIRequestOptions,
  signal?: AbortSignal,
): Promise<HealthResponse> {
  const resp = await request(opts, '/health', {
    headers: { Accept: 'application/json' },
    signal,
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
  return (await resp.json()) as HealthResponse;
}

// ── Hub / Multi-Project APIs (always root-scoped) ─────────────────────────

export async function fetchProjects(
  opts: AGUIRequestOptions,
): Promise<{ primaryProjectId: string; projects: ProjectInfo[] }> {
  const resp = await request({ ...opts, baseUrl: '' }, '/projects', {
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
  return (await resp.json()) as { primaryProjectId: string; projects: ProjectInfo[] };
}

export async function addProject(
  opts: AGUIRequestOptions,
  payload: AddProjectInput,
): Promise<{ project: ProjectInfo; projects: ProjectInfo[] }> {
  const resp = await request({ ...opts, baseUrl: '' }, '/projects', {
    method: 'POST',
    headers: {
    'Content-Type': 'application/json',
    Accept: 'application/json',
    },
    body: JSON.stringify(payload),
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
  return (await resp.json()) as { project: ProjectInfo; projects: ProjectInfo[] };
}

export async function deleteProject(
  opts: AGUIRequestOptions,
  projectId: string,
): Promise<{ projects: ProjectInfo[] }> {
  const resp = await request({ ...opts, baseUrl: '' }, `/projects/${encodeURIComponent(projectId)}`, {
    method: 'DELETE',
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
  return (await resp.json()) as { projects: ProjectInfo[] };
}

export async function browseDirectories(
  opts: AGUIRequestOptions,
  path?: string | null,
): Promise<DirectoryListing> {
  const qs = path?.trim() ? `?path=${encodeURIComponent(path.trim())}` : '';
  const resp = await request({ ...opts, baseUrl: '' }, `/fs/dirs${qs}`, {
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
  return (await resp.json()) as DirectoryListing;
}

// ── Models, settings, workspace files, ask-user, plugins ──────────────────

export async function fetchModels(
  opts: AGUIRequestOptions,
): Promise<{ active: string; activeDisplayName?: string | null; models: ModelChoice[] }> {
  const resp = await request(opts, '/models', {
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
  return (await resp.json()) as {
    active: string;
    activeDisplayName?: string | null;
    models: ModelChoice[];
  };
}

export async function switchModel(
  opts: AGUIRequestOptions,
  modelRef: string,
): Promise<{
  model: string;
  modelDisplayName?: string | null;
  reasoningEffort?: ReasoningEffort | null;
  contextWindow: number | null;
}> {
  const resp = await request(opts, '/model', {
    method: 'POST',
    headers: {
    'Content-Type': 'application/json',
    Accept: 'application/json',
    },
    body: JSON.stringify({ model: modelRef }),
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
  return (await resp.json()) as {
    model: string;
    modelDisplayName?: string | null;
    reasoningEffort?: ReasoningEffort | null;
    contextWindow: number | null;
  };
}

export async function setReasoningEffort(
  opts: AGUIRequestOptions,
  effort: ReasoningEffort | null,
): Promise<{ reasoningEffort: ReasoningEffort | null }> {
  const resp = await request(opts, '/reasoning', {
    method: 'POST',
    headers: {
    'Content-Type': 'application/json',
    Accept: 'application/json',
    },
    body: JSON.stringify({ effort }),
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
  return (await resp.json()) as { reasoningEffort: ReasoningEffort | null };
}

export async function setPermissionMode(
  opts: AGUIRequestOptions,
  mode: PermissionMode,
): Promise<{ permissionMode: PermissionMode }> {
  const resp = await request(opts, '/permission-mode', {
    method: 'POST',
    headers: {
    'Content-Type': 'application/json',
    Accept: 'application/json',
    },
    body: JSON.stringify({ mode }),
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
  return (await resp.json()) as { permissionMode: PermissionMode };
}

export async function fetchWorkspaceFiles(
  opts: AGUIRequestOptions,
  params?: { query?: string; limit?: number; threadId?: string },
): Promise<string[]> {
  const qs = new URLSearchParams();
  if (params?.query?.trim()) qs.set('q', params.query.trim());
  if (params?.limit) qs.set('limit', String(params.limit));
  if (params?.threadId) qs.set('threadId', params.threadId);
  const suffix = qs.toString() ? `/files?${qs.toString()}` : '/files';
  const resp = await request(opts, suffix, {
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
  const data = (await resp.json()) as { files?: string[] };
  return data.files ?? [];
}

export async function fetchAgents(opts: AGUIRequestOptions, path?: string): Promise<AgentChoice[]> {
  const suffix = path ? `/agents?path=${encodeURIComponent(path)}` : '/agents';
  return (await (await contextRequest(opts, suffix)).json()).agents;
}

export async function wakeProject(opts: AGUIRequestOptions, projectId: string): Promise<void> {
  await contextRequest({ ...opts, baseUrl: '' }, `/projects/${encodeURIComponent(projectId)}/wake`, {
    method: 'POST',
  });
}
