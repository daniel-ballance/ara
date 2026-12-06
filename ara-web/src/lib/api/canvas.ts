import type { CanvasCommitValue, CanvasPage, CanvasTemplateLoadError, CanvasTemplateSummary, PermissionMode, ReasoningEffort, SaveCanvasTemplateInput, ThreadSurfacesProjection, TileSize } from '../types';
import { type AGUIRequestOptions, request, requireAuthorization, requireSuccess } from './http';

// ── Dynamic Canvas APIs ───────────────────────────────────────────────────

export async function fetchThreadSurfaces(
  opts: AGUIRequestOptions,
  threadId: string,
): Promise<ThreadSurfacesProjection> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/surfaces`, {
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as ThreadSurfacesProjection;
}

export async function promoteThreadSurface(
  opts: AGUIRequestOptions,
  threadId: string,
  instanceId: string,
  body?: { expectedLayoutRev?: number; size?: TileSize; pageId?: string; pageTitle?: string },
): Promise<{ ok: boolean; instanceId: string; commit: CanvasCommitValue | null }> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/surfaces/${encodeURIComponent(instanceId)}/promote`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(body ?? {}),
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as { ok: boolean; instanceId: string; commit: CanvasCommitValue | null };
}

export async function arrangeThreadSurfaces(
  opts: AGUIRequestOptions,
  threadId: string,
  body: {
    expectedLayoutRev?: number;
    order?: string[];
    sizes?: Record<string, TileSize>;
    pageId?: string;
    moveTiles?: Record<string, string>;
  },
): Promise<{ ok: boolean; commit: CanvasCommitValue | null }> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/surfaces/arrange`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(body),
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as { ok: boolean; commit: CanvasCommitValue | null };
}

export async function resetThreadSurfacesLayout(
  opts: AGUIRequestOptions,
  threadId: string,
): Promise<{ ok: boolean; commit: CanvasCommitValue }> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/surfaces/reset-layout`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: '{}',
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as { ok: boolean; commit: CanvasCommitValue };
}

export async function dismissThreadSurface(
  opts: AGUIRequestOptions,
  threadId: string,
  instanceId: string,
): Promise<{ ok: boolean; undoToken: string | null; commit: CanvasCommitValue | null }> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/surfaces/${encodeURIComponent(instanceId)}`, {
    method: 'DELETE',
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as {
    ok: boolean;
    undoToken: string | null;
    commit: CanvasCommitValue | null;
  };
}

export async function fetchCanvasTemplates(
  opts: AGUIRequestOptions,
  params?: { query?: string; tag?: string },
): Promise<{ templates: CanvasTemplateSummary[]; errors: CanvasTemplateLoadError[] }> {
  const qs = new URLSearchParams();
  if (params?.query) qs.set('query', params.query);
  if (params?.tag) qs.set('tag', params.tag);
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  const resp = await request(opts, `/canvases/templates${suffix}`, {
    method: 'GET',
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as {
    templates: CanvasTemplateSummary[];
    errors: CanvasTemplateLoadError[];
  };
}

/** `skipped: true` (`reason: 'not_pristine'`) when `onlyIfPristine` found an already-populated Canvas. */
type ApplyCanvasTemplateResult =
  | { ok: boolean; skipped?: false; templateName: string; tileCount: number; commit: CanvasCommitValue }
  | { ok: boolean; skipped: true; reason?: string; commit?: null };

export async function applyThreadCanvasTemplate(
  opts: AGUIRequestOptions,
  threadId: string,
  body: {
    name: string;
    data?: Record<string, unknown> | null;
    mode?: 'replace' | 'append' | 'new_page' | null;
    tileIds?: string[] | null;
    pageId?: string | null;
    pageTitle?: string | null;
    onlyIfPristine?: boolean;
  },
): Promise<ApplyCanvasTemplateResult> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/surfaces/apply-template`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(body),
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as ApplyCanvasTemplateResult;
}

export async function saveThreadCanvasTemplate(
  opts: AGUIRequestOptions,
  threadId: string,
  body: SaveCanvasTemplateInput,
): Promise<{
  ok: boolean;
  name: string;
  scope: 'workspace' | 'user';
  path: string;
  tileCount: number;
  skippedExtensionTiles: string[];
}> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/surfaces/save-template`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(body),
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as {
    ok: boolean;
    name: string;
    scope: 'workspace' | 'user';
    path: string;
    tileCount: number;
    skippedExtensionTiles: string[];
  };
}

export async function deleteCanvasTemplate(
  opts: AGUIRequestOptions,
  name: string,
  scope: 'workspace' | 'user' = 'workspace',
): Promise<{ ok: boolean; deleted: boolean; name: string; scope: string; path: string }> {
  const resp = await request(opts, `/canvases/templates/${encodeURIComponent(name)}?scope=${encodeURIComponent(scope)}`, {
    method: 'DELETE',
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as {
    ok: boolean;
    deleted: boolean;
    name: string;
    scope: string;
    path: string;
  };
}

export async function createThreadCanvasPage(
  opts: AGUIRequestOptions,
  threadId: string,
  body: { title: string; pageId?: string; afterPageId?: string },
): Promise<{ ok: boolean; page: CanvasPage; commit: CanvasCommitValue }> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/surfaces/pages`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(body),
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as { ok: boolean; page: CanvasPage; commit: CanvasCommitValue };
}

export async function renameThreadCanvasPage(
  opts: AGUIRequestOptions,
  threadId: string,
  pageId: string,
  title: string,
): Promise<{ ok: boolean; page: CanvasPage; commit: CanvasCommitValue | null }> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/surfaces/pages/${encodeURIComponent(pageId)}`, {
    method: 'PATCH',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify({ title }),
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as { ok: boolean; page: CanvasPage; commit: CanvasCommitValue | null };
}

export async function reorderThreadCanvasPages(
  opts: AGUIRequestOptions,
  threadId: string,
  body: { pageOrder: string[]; expectedLayoutRev?: number },
): Promise<{ ok: boolean; commit: CanvasCommitValue | null }> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/surfaces/pages/reorder`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(body),
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as { ok: boolean; commit: CanvasCommitValue | null };
}

export async function removeThreadCanvasPage(
  opts: AGUIRequestOptions,
  threadId: string,
  pageId: string,
  moveTilesTo?: string,
): Promise<{ ok: boolean; commit: CanvasCommitValue }> {
  const qs = moveTilesTo ? `?moveTilesTo=${encodeURIComponent(moveTilesTo)}` : '';
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/surfaces/pages/${encodeURIComponent(pageId)}${qs}`, {
    method: 'DELETE',
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as { ok: boolean; commit: CanvasCommitValue };
}

export async function moveThreadSurfaceToPage(
  opts: AGUIRequestOptions,
  threadId: string,
  instanceId: string,
  body: { targetPageId: string; targetPageTitle?: string },
): Promise<{ ok: boolean; instanceId: string; pageId: string; commit: CanvasCommitValue | null }> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/surfaces/${encodeURIComponent(instanceId)}/move-page`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(body),
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as {
    ok: boolean;
    instanceId: string;
    pageId: string;
    commit: CanvasCommitValue | null;
  };
}

export async function restoreThreadSurface(
  opts: AGUIRequestOptions,
  threadId: string,
  instanceId: string,
  undoToken: string,
): Promise<{ ok: boolean; instanceId: string; commit: CanvasCommitValue }> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/surfaces/${encodeURIComponent(instanceId)}/restore`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify({ undoToken }),
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as { ok: boolean; instanceId: string; commit: CanvasCommitValue };
}

export async function triggerThreadSurfaceAction(
  opts: AGUIRequestOptions,
  threadId: string,
  body: {
    model?: string;
    reasoningEffort?: ReasoningEffort;
    permissionMode?: PermissionMode;
    instanceId?: string;
    surfaceId?: string;
    actionId?: string;
    sourceComponentId?: string;
    label?: string;
    payload?: Record<string, unknown>;
    dataModel?: Record<string, unknown>;
    confirmed?: boolean;
    /** Server-issued token for the exact challenge the user confirmed (never re-derived client-side). */
    confirmationToken?: string;
    action?: {
      name: string;
      surfaceId: string;
      sourceComponentId: string;
      timestamp: string;
      context: Record<string, unknown>;
      userMessage?: string;
    };
  },
): Promise<{
  ok: boolean;
  code?: string;
  mode: 'extension' | 'code' | 'code+prompt' | 'steer' | 'turn' | 'mcp_tool';
  instanceId: string;
  tool?: string;
  runId?: string | null;
  entryId?: string | null;
  message?: string | null;
  detail?: string | null;
  dataModel?: Record<string, unknown> | null;
  confirmation?: import('../types').ToolConfirmationPayload;
}> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/surface-action`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(body),
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as {
    ok: boolean;
    code?: string;
    mode: 'extension' | 'code' | 'code+prompt' | 'steer' | 'turn' | 'mcp_tool';
    instanceId: string;
    tool?: string;
    runId?: string | null;
    entryId?: string | null;
    message?: string | null;
    detail?: string | null;
    dataModel?: Record<string, unknown> | null;
    confirmation?: import('../types').ToolConfirmationPayload;
  };
}

export async function postCanvasPresence(
  opts: AGUIRequestOptions,
  threadId: string,
  body: {
    activePageId?: string | null;
    focusedInstanceId?: string | null;
    clientId: string;
    clientKind: 'web' | 'tui' | 'other';
    leaving?: boolean;
  },
): Promise<void> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/canvas/presence`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(body),
  });
  requireAuthorization(resp);
}

export async function patchThreadSurfaceData(
  opts: AGUIRequestOptions,
  threadId: string,
  instanceId: string,
  body: { patch: Record<string, unknown>; deletes: string[]; clientMutationId: string },
): Promise<{ ok: boolean; instanceId: string; contentRev: number; commit?: CanvasCommitValue }> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/surfaces/${encodeURIComponent(instanceId)}/data`, {
    method: 'PATCH',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(body),
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as {
    ok: boolean;
    instanceId: string;
    contentRev: number;
    commit?: CanvasCommitValue;
  };
}
