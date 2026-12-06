import type {
  AGUIEvent,
  AgentChoice, AddProjectInput, ContextFileEntry, ContextSnapshot,
  CanvasCommitValue,
  CanvasPage,
  CanvasTemplateLoadError,
  CanvasTemplateSummary,
  ClientPerfBatch,
  CommandSpec,
  DirectoryListing,
  ExtensionsSnapshot,
  HealthResponse,
  InterruptDecision,
  ModelChoice,
  PermissionMode,
  PluginLoadError,
  PluginSummary,
  ProjectInfo,
  QueuedPrompt,
  ReasoningEffort,
  SaveCanvasTemplateInput,
  SessionSummary,
  StatusChip,
  ThreadSnapshotResponse,
  ThreadSurfacesProjection,
  TileSize,
  UserContentPart,
  WireMessage,
} from './types';

export interface AGUIRequestOptions {
  baseUrl?: string;
  token?: string | null;
}

export class HttpStatusError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

export class UnauthorizedError extends Error {
  constructor(message = 'Authentication required') {
    super(message);
    this.name = 'UnauthorizedError';
  }
}

export class ThreadRunRequestError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

function buildUrl(baseUrl: string, path: string): string {
  const cleanBase = baseUrl.replace(/\/+$/, '');
  const cleanPath = path.startsWith('/') ? path : `/${path}`;
  return cleanBase ? `${cleanBase}${cleanPath}` : cleanPath;
}

function buildHeaders(
  token: string | null | undefined,
  extra: Record<string, string> = {},
): Record<string, string> {
  const headers: Record<string, string> = { ...extra };
  const trimmed = token?.trim();
  if (trimmed) {
    headers['Authorization'] = `Bearer ${trimmed}`;
  }
  return headers;
}

async function readErrorDetail(resp: Response): Promise<string> {
  try {
    const text = await resp.text();
    if (!text.trim()) return `HTTP ${resp.status}`;
    try {
      const parsed = JSON.parse(text) as { detail?: unknown };
      if (typeof parsed.detail === 'string') return parsed.detail;
      return text.slice(0, 240);
    } catch {
      return text.slice(0, 240);
    }
  } catch {
    return `HTTP ${resp.status}`;
  }
}

export async function fetchHealth(
  opts: AGUIRequestOptions,
  signal?: AbortSignal,
): Promise<HealthResponse> {
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', '/health'), {
    headers: buildHeaders(opts.token, { Accept: 'application/json' }),
    signal,
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  return (await resp.json()) as HealthResponse;
}

export async function fetchSessions(
  opts: AGUIRequestOptions,
  params?: { all?: boolean; query?: string; includeArchived?: boolean; limit?: number },
): Promise<SessionSummary[]> {
  const qs = new URLSearchParams();
  if (params?.all) qs.set('all', 'true');
  if (params?.query?.trim()) qs.set('query', params.query.trim());
  if (params?.includeArchived === false) qs.set('include_archived', 'false');
  if (params?.limit) qs.set('limit', String(params.limit));
  const suffix = qs.toString() ? `/sessions?${qs.toString()}` : '/sessions';
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', suffix), {
    headers: buildHeaders(opts.token, { Accept: 'application/json' }),
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  const data = (await resp.json()) as { sessions?: SessionSummary[] };
  return data.sessions ?? [];
}

export async function createSession(
  opts: AGUIRequestOptions,
  params?: { sessionId?: string; title?: string; agent?: string },
): Promise<SessionSummary | null> {
  const body: Record<string, unknown> = {};
  if (params?.sessionId) body.sessionId = params.sessionId;
  if (params?.title) body.title = params.title;
  if (params?.agent) body.agent = params.agent;
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', '/sessions'), {
    method: 'POST',
    headers: buildHeaders(opts.token, {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    }),
    body: JSON.stringify(body),
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (resp.status === 404 || resp.status === 405) return null;
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  const data = (await resp.json()) as { summary?: SessionSummary };
  return data?.summary?.session_id ? data.summary : null;
}

export async function fetchSession(
  opts: AGUIRequestOptions,
  sessionId: string,
): Promise<{
  summary: SessionSummary;
  snapshot: AGUIEvent;
  status?: string;
  queue?: QueuedPrompt[];
  model?: string | null;
  modelDisplayName?: string | null;
  reasoningEffort?: ReasoningEffort | null;
  contextWindow?: number | null;
}> {
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/sessions/${encodeURIComponent(sessionId)}`),
    { headers: buildHeaders(opts.token, { Accept: 'application/json' }) },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  return (await resp.json()) as {
    summary: SessionSummary;
    snapshot: AGUIEvent;
    status?: string;
    queue?: QueuedPrompt[];
    model?: string | null;
    modelDisplayName?: string | null;
    reasoningEffort?: ReasoningEffort | null;
    contextWindow?: number | null;
  };
}

export async function patchSession(
  opts: AGUIRequestOptions,
  sessionId: string,
  patch: {
    title?: string;
    pinned?: boolean;
    archived?: boolean;
    settled?: boolean;
    /** ISO instant to snooze until; `null` wakes the thread now. */
    snoozed_until?: string | null;
    visited?: boolean;
    unread?: boolean;
  },
): Promise<SessionSummary> {
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/sessions/${encodeURIComponent(sessionId)}`),
    {
      method: 'PATCH',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify(patch),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  const data = (await resp.json()) as { summary: SessionSummary };
  return data.summary;
}

export async function resumeSession(
  opts: AGUIRequestOptions,
  sessionId: string,
): Promise<{
  summary: SessionSummary;
  snapshot: AGUIEvent;
  model?: string | null;
  modelDisplayName?: string | null;
  reasoningEffort?: ReasoningEffort | null;
  contextWindow?: number | null;
}> {
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/sessions/${encodeURIComponent(sessionId)}/resume`),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, { Accept: 'application/json' }),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  return (await resp.json()) as {
    summary: SessionSummary;
    snapshot: AGUIEvent;
    model?: string | null;
    modelDisplayName?: string | null;
    reasoningEffort?: ReasoningEffort | null;
    contextWindow?: number | null;
  };
}

export async function forkSession(
  opts: AGUIRequestOptions,
  sessionId?: string | null,
  title?: string | null,
  turnIndex?: number | null,
): Promise<{ summary: SessionSummary; snapshot: AGUIEvent }> {
  const body: Record<string, unknown> = {};
  if (sessionId) body.session_id = sessionId;
  if (title) body.title = title;
  if (typeof turnIndex === 'number') body.turn_index = turnIndex;
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', '/sessions/fork'), {
    method: 'POST',
    headers: buildHeaders(opts.token, {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    }),
    body: JSON.stringify(body),
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  return (await resp.json()) as { summary: SessionSummary; snapshot: AGUIEvent };
}

export async function deleteSession(
  opts: AGUIRequestOptions,
  sessionId: string,
): Promise<{ ok: boolean; status: number; detail?: string }> {
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/sessions/${encodeURIComponent(sessionId)}`),
    {
      method: 'DELETE',
      headers: buildHeaders(opts.token, { Accept: 'application/json' }),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (resp.ok) return { ok: true, status: resp.status };
  return { ok: false, status: resp.status, detail: await readErrorDetail(resp) };
}

// ── Server-owned threads, replay, queue, compact, export, worktree ────────

export async function fetchThreadSnapshot(
  opts: AGUIRequestOptions,
  threadId: string,
  signal?: AbortSignal,
): Promise<ThreadSnapshotResponse> {
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/threads/${encodeURIComponent(threadId)}/snapshot`),
    { headers: buildHeaders(opts.token, { Accept: 'application/json' }), signal },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  return (await resp.json()) as ThreadSnapshotResponse;
}

export async function startThreadRun(
  opts: AGUIRequestOptions,
  threadId: string,
  payload: {
    prompt?: string;
    content?: UserContentPart[];
    runId?: string;
    traceparent?: string;
    messageId?: string;
    model?: string;
    agent?: string;
    reasoningEffort?: ReasoningEffort | null;
    permissionMode?: PermissionMode;
    queueMode?: 'steer' | 'followUp';
    resume?: InterruptDecision[];
    a2uiAction?: {
      version: '1.0';
      action: {
        name: string;
        surfaceId: string;
        sourceComponentId: string;
        timestamp: string;
        context: Record<string, unknown>;
        userMessage?: string;
      };
    };
  },
): Promise<{
  threadId: string;
  runId?: string;
  seq?: number;
  status: string;
  queued?: boolean;
  entry?: QueuedPrompt;
}> {
  const body: Record<string, unknown> = {};
  if (payload.runId) body.runId = payload.runId;
  if (payload.agent) body.agent = payload.agent;
  if (payload.prompt !== undefined) body.prompt = payload.prompt;
  if (payload.content && payload.content.length > 0) body.content = payload.content;
  if (payload.messageId) body.messageId = payload.messageId;
  if (payload.model) body.model = payload.model;
  if (payload.reasoningEffort !== undefined) body.reasoningEffort = payload.reasoningEffort;
  if (payload.permissionMode) body.permissionMode = payload.permissionMode;
  if (payload.queueMode) body.queueMode = payload.queueMode;
  if (payload.a2uiAction) body.a2uiAction = payload.a2uiAction;
  if (payload.resume && payload.resume.length > 0) {
    body.resume = payload.resume.map((dec) => ({
      interruptId: dec.interrupt_id,
      status: dec.cancelled ? 'cancelled' : 'resolved',
      ...(dec.cancelled
        ? {}
        : {
            payload: {
              approved: dec.approved,
              ...(dec.reason ? { reason: dec.reason } : {}),
            },
          }),
    }));
  }

  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/threads/${encodeURIComponent(threadId)}/runs`),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
        ...(payload.traceparent ? { traceparent: payload.traceparent } : {}),
      }),
      body: JSON.stringify(body),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new ThreadRunRequestError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as {
    threadId: string;
    runId?: string;
    seq?: number;
    status: string;
    queued?: boolean;
    entry?: QueuedPrompt;
  };
}

export async function postClientPerf(
  baseUrl: string,
  token: string | null,
  batch: ClientPerfBatch,
): Promise<void> {
  await fetch(buildUrl(baseUrl, '/telemetry/client'), {
    method: 'POST',
    keepalive: true,
    redirect: 'error',
    credentials: 'omit',
    headers: buildHeaders(token, { 'Content-Type': 'application/json' }),
    body: JSON.stringify(batch),
  });
}

export async function cancelThreadRun(opts: AGUIRequestOptions, threadId: string): Promise<void> {
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/threads/${encodeURIComponent(threadId)}/cancel`),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, { Accept: 'application/json' }),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
}

export async function enqueueThreadPrompt(
  opts: AGUIRequestOptions,
  threadId: string,
  text: string,
  kind: 'steer' | 'followUp' = 'followUp',
  content?: UserContentPart[],
): Promise<QueuedPrompt> {
  const payload: Record<string, unknown> = { text, kind };
  if (content && content.length > 0) payload.content = content;
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/threads/${encodeURIComponent(threadId)}/queue`),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify(payload),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  const data = (await resp.json()) as { entry: QueuedPrompt };
  return data.entry;
}

export async function patchThreadQueueItem(
  opts: AGUIRequestOptions,
  threadId: string,
  entryId: string,
  patch: { text?: string; kind?: 'steer' | 'followUp' },
): Promise<QueuedPrompt> {
  const resp = await fetch(
    buildUrl(
      opts.baseUrl ?? '',
      `/threads/${encodeURIComponent(threadId)}/queue/${encodeURIComponent(entryId)}`,
    ),
    {
      method: 'PATCH',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify(patch),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  const data = (await resp.json()) as { entry: QueuedPrompt };
  return data.entry;
}

export async function deleteThreadQueueItem(
  opts: AGUIRequestOptions,
  threadId: string,
  entryId: string,
): Promise<void> {
  const resp = await fetch(
    buildUrl(
      opts.baseUrl ?? '',
      `/threads/${encodeURIComponent(threadId)}/queue/${encodeURIComponent(entryId)}`,
    ),
    {
      method: 'DELETE',
      headers: buildHeaders(opts.token, { Accept: 'application/json' }),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
}

export async function compactThread(
  opts: AGUIRequestOptions,
  threadId: string,
  focus?: string | null,
): Promise<{
  result: {
    before_messages: number;
    after_messages: number;
    before_tokens: number;
    after_tokens: number;
    compacted: boolean;
  };
  snapshot: AGUIEvent;
}> {
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/threads/${encodeURIComponent(threadId)}/compact`),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify(focus ? { focus } : {}),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  return (await resp.json()) as {
    result: {
      before_messages: number;
      after_messages: number;
      before_tokens: number;
      after_tokens: number;
      compacted: boolean;
    };
    snapshot: AGUIEvent;
  };
}

export async function createThreadWorktree(
  opts: AGUIRequestOptions,
  threadId: string,
  branch?: string | null,
): Promise<{ thread_id: string; worktree_path: string; branch: string }> {
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/threads/${encodeURIComponent(threadId)}/worktree`),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify(branch ? { branch } : {}),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  return (await resp.json()) as { thread_id: string; worktree_path: string; branch: string };
}

export async function exportThreadBlob(
  opts: AGUIRequestOptions,
  threadId: string,
  format: 'html' | 'jsonl' = 'html',
): Promise<{ blob: Blob; filename: string }> {
  const resp = await fetch(
    buildUrl(
      opts.baseUrl ?? '',
      `/threads/${encodeURIComponent(threadId)}/export?format=${format}`,
    ),
    { headers: buildHeaders(opts.token) },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  const blob = await resp.blob();
  const ext = format === 'jsonl' ? 'jsonl' : 'html';
  return { blob, filename: `ara-${threadId.slice(0, 12)}.${ext}` };
}

// ── Hub / Multi-Project APIs (always root-scoped) ─────────────────────────

export async function fetchProjects(
  opts: AGUIRequestOptions,
): Promise<{ primaryProjectId: string; projects: ProjectInfo[] }> {
  const resp = await fetch(buildUrl('', '/projects'), {
    headers: buildHeaders(opts.token, { Accept: 'application/json' }),
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  return (await resp.json()) as { primaryProjectId: string; projects: ProjectInfo[] };
}

export async function addProject(
  opts: AGUIRequestOptions,
  payload: AddProjectInput,
): Promise<{ project: ProjectInfo; projects: ProjectInfo[] }> {
  const resp = await fetch(buildUrl('', '/projects'), {
    method: 'POST',
    headers: buildHeaders(opts.token, {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    }),
    body: JSON.stringify(payload),
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  return (await resp.json()) as { project: ProjectInfo; projects: ProjectInfo[] };
}

export async function deleteProject(
  opts: AGUIRequestOptions,
  projectId: string,
): Promise<{ projects: ProjectInfo[] }> {
  const resp = await fetch(buildUrl('', `/projects/${encodeURIComponent(projectId)}`), {
    method: 'DELETE',
    headers: buildHeaders(opts.token, { Accept: 'application/json' }),
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  return (await resp.json()) as { projects: ProjectInfo[] };
}

export async function browseDirectories(
  opts: AGUIRequestOptions,
  path?: string | null,
): Promise<DirectoryListing> {
  const qs = path?.trim() ? `?path=${encodeURIComponent(path.trim())}` : '';
  const resp = await fetch(buildUrl('', `/fs/dirs${qs}`), {
    headers: buildHeaders(opts.token, { Accept: 'application/json' }),
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  return (await resp.json()) as DirectoryListing;
}

// ── Models, settings, workspace files, ask-user, plugins ──────────────────

export async function fetchModels(
  opts: AGUIRequestOptions,
): Promise<{ active: string; activeDisplayName?: string | null; models: ModelChoice[] }> {
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', '/models'), {
    headers: buildHeaders(opts.token, { Accept: 'application/json' }),
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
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
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', '/model'), {
    method: 'POST',
    headers: buildHeaders(opts.token, {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    }),
    body: JSON.stringify({ model: modelRef }),
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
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
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', '/reasoning'), {
    method: 'POST',
    headers: buildHeaders(opts.token, {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    }),
    body: JSON.stringify({ effort }),
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  return (await resp.json()) as { reasoningEffort: ReasoningEffort | null };
}

export async function setPermissionMode(
  opts: AGUIRequestOptions,
  mode: PermissionMode,
): Promise<{ permissionMode: PermissionMode }> {
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', '/permission-mode'), {
    method: 'POST',
    headers: buildHeaders(opts.token, {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    }),
    body: JSON.stringify({ mode }),
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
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
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', suffix), {
    headers: buildHeaders(opts.token, { Accept: 'application/json' }),
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  const data = (await resp.json()) as { files?: string[] };
  return data.files ?? [];
}

export async function submitAskUserAnswer(
  opts: AGUIRequestOptions,
  requestId: string,
  payload: {
    answers: Record<string, string[]>;
    custom_answers?: Record<string, string>;
    cancelled?: boolean;
  },
): Promise<void> {
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/ask-user/${encodeURIComponent(requestId)}`),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify({
        answers: payload.answers,
        custom_answers: payload.custom_answers ?? {},
        cancelled: Boolean(payload.cancelled),
      }),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
}

export async function reloadPlugins(opts: AGUIRequestOptions): Promise<Record<string, unknown>> {
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', '/reload'), {
    method: 'POST',
    headers: buildHeaders(opts.token, { Accept: 'application/json' }),
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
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
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', '/extensions'), {
    headers: buildHeaders(opts.token, { Accept: 'application/json' }),
    signal,
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as ExtensionsSnapshot;
}

export async function setPluginEnabled(
  opts: AGUIRequestOptions,
  name: string,
  enabled: boolean,
  scope: 'user' | 'workspace' = 'user',
): Promise<ExtensionsMutationResponse> {
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/plugins/${encodeURIComponent(name)}`),
    {
      method: 'PATCH',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify({ enabled, scope }),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as ExtensionsMutationResponse;
}

export async function setMcpServerEnabled(
  opts: AGUIRequestOptions,
  name: string,
  enabled: boolean,
  scope?: 'user' | 'workspace',
): Promise<ExtensionsMutationResponse> {
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/mcp/${encodeURIComponent(name)}`),
    {
      method: 'PATCH',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify(scope ? { enabled, scope } : { enabled }),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as ExtensionsMutationResponse;
}

export async function connectMcpServer(
  opts: AGUIRequestOptions,
  name: string,
  reconnect = false,
): Promise<ExtensionsMutationResponse> {
  const action = reconnect ? 'reconnect' : 'connect';
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/mcp/${encodeURIComponent(name)}/${action}`),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, { Accept: 'application/json' }),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as ExtensionsMutationResponse;
}

export async function reconnectAllMcpServers(
  opts: AGUIRequestOptions,
): Promise<ExtensionsMutationResponse> {
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', '/mcp/reconnect'), {
    method: 'POST',
    headers: buildHeaders(opts.token, { Accept: 'application/json' }),
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as ExtensionsMutationResponse;
}

export async function approveWorkspaceTrust(
  opts: AGUIRequestOptions,
  scope: 'workspace' | 'mcp' = 'workspace',
): Promise<ExtensionsMutationResponse> {
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', '/trust'), {
    method: 'POST',
    headers: buildHeaders(opts.token, {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    }),
    body: JSON.stringify({ scope }),
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as ExtensionsMutationResponse;
}

export async function revokeWorkspaceTrust(
  opts: AGUIRequestOptions,
): Promise<ExtensionsMutationResponse> {
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', '/trust'), {
    method: 'DELETE',
    headers: buildHeaders(opts.token, { Accept: 'application/json' }),
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as ExtensionsMutationResponse;
}

async function* parseSseStream(
  response: Response,
  signal?: AbortSignal,
  onActivity?: () => void,
): AsyncGenerator<AGUIEvent> {
  if (!response.body) return;
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let dataLines: string[] = [];

  try {
    while (true) {
      if (signal?.aborted) break;
      const { value, done } = await reader.read();
      if (done) break;
      onActivity?.();
      buffer += decoder.decode(value, { stream: true });

      let newlineIdx = buffer.indexOf('\n');
      while (newlineIdx !== -1) {
        const rawLine = buffer.slice(0, newlineIdx).replace(/\r$/, '');
        buffer = buffer.slice(newlineIdx + 1);

        if (rawLine === '') {
          if (dataLines.length > 0) {
            const payload = dataLines.join('\n').trim();
            dataLines = [];
            if (payload && payload !== '[DONE]') {
              try {
                yield JSON.parse(payload) as AGUIEvent;
              } catch {
                // Ignore malformed keepalive or partial frames
              }
            }
          }
        } else if (rawLine.startsWith('data:')) {
          dataLines.push(rawLine.slice(5).trimStart());
        }

        newlineIdx = buffer.indexOf('\n');
      }
    }

    if (dataLines.length > 0) {
      const payload = dataLines.join('\n').trim();
      if (payload && payload !== '[DONE]') {
        try {
          yield JSON.parse(payload) as AGUIEvent;
        } catch {
          // Ignore trailing partial frame
        }
      }
    }
  } finally {
    try {
      await reader.cancel();
    } catch {
      // Ignore cancel errors
    }
  }
}

export async function* streamMultiplexedThreadEvents(
  opts: AGUIRequestOptions,
  afterSeq: number,
  signal?: AbortSignal,
  callbacks?: {
    runtimeId?: string | null;
    onOpen?: () => void;
    onActivity?: () => void;
  },
): AsyncGenerator<AGUIEvent> {
  const query = new URLSearchParams({ after: String(Math.max(0, afterSeq)) });
  if (callbacks?.runtimeId) query.set('runtimeId', callbacks.runtimeId);
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/threads/events?${query}`),
    {
      headers: buildHeaders(opts.token, {
        Accept: 'text/event-stream',
        ...(afterSeq > 0 ? { 'Last-Event-ID': String(afterSeq) } : {}),
      }),
      signal,
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  callbacks?.onOpen?.();
  yield* parseSseStream(resp, signal, callbacks?.onActivity);
}

export async function* streamAguiRun(
  opts: AGUIRequestOptions,
  params: {
    threadId: string;
    runId: string;
    traceparent?: string;
    messages: WireMessage[];
    resume?: InterruptDecision[];
    signal?: AbortSignal;
    forwardedProps?: Record<string, unknown>;
  },
): AsyncGenerator<AGUIEvent> {
  const payload: Record<string, unknown> = {
    threadId: params.threadId,
    runId: params.runId,
    protocolVersion: '1.0',
    state: {},
    messages: params.messages,
    tools: [],
    context: [],
    forwardedProps: params.forwardedProps ?? {},
  };
  if (params.resume && params.resume.length > 0) {
    payload.resume = params.resume.map((dec) => ({
      interruptId: dec.interrupt_id,
      status: dec.cancelled ? 'cancelled' : 'resolved',
      ...(dec.cancelled
        ? {}
        : {
            payload: {
              approved: dec.approved,
              ...(dec.reason ? { reason: dec.reason } : {}),
            },
          }),
    }));
  }

  const resp = await fetch(buildUrl(opts.baseUrl ?? '', '/ag-ui'), {
    method: 'POST',
    headers: buildHeaders(opts.token, {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
      ...(params.traceparent ? { traceparent: params.traceparent } : {}),
    }),
    body: JSON.stringify(payload),
    signal: params.signal,
  });

  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));

  yield* parseSseStream(resp, params.signal);
}

export async function* streamCommand(
  opts: AGUIRequestOptions,
  command: string,
  signal?: AbortSignal,
  threadId?: string | null,
): AsyncGenerator<AGUIEvent> {
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', '/commands'), {
    method: 'POST',
    headers: buildHeaders(opts.token, {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    }),
    body: JSON.stringify({ command, ...(threadId ? { threadId } : {}) }),
    signal,
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  yield* parseSseStream(resp, signal);
}

export async function fetchCustomizations(
  opts: AGUIRequestOptions,
  signal?: AbortSignal,
): Promise<import('./types').CustomizationsManifest> {
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', '/customizations'), {
    method: 'GET',
    headers: buildHeaders(opts.token, { Accept: 'application/json' }),
    signal,
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as import('./types').CustomizationsManifest;
}

export async function fetchCustomizationAsset(
  opts: AGUIRequestOptions,
  assetPath: string,
  signal?: AbortSignal,
): Promise<string> {
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', assetPath), {
    method: 'GET',
    headers: buildHeaders(opts.token),
    signal,
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return await resp.text();
}

export async function* dispatchA2UIAction(
  opts: AGUIRequestOptions,
  payload: {
    version: '1.0';
    action: {
      name: string;
      surfaceId: string;
      sourceComponentId: string;
      timestamp: string;
      context: Record<string, unknown>;
      userMessage?: string;
    };
    threadId?: string | null;
  },
  signal?: AbortSignal,
): AsyncGenerator<AGUIEvent> {
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', '/a2ui/action'), {
    method: 'POST',
    headers: buildHeaders(opts.token, {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    }),
    body: JSON.stringify(payload),
    signal,
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  yield* parseSseStream(resp, signal);
}

export async function* streamBackgroundEvents(
  opts: AGUIRequestOptions,
  threadId: string,
  signal?: AbortSignal,
): AsyncGenerator<AGUIEvent> {
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/events?thread_id=${encodeURIComponent(threadId)}`),
    {
      headers: buildHeaders(opts.token, { Accept: 'text/event-stream' }),
      signal,
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  yield* parseSseStream(resp, signal);
}

// ── Dynamic Canvas APIs ───────────────────────────────────────────────────

export async function fetchThreadSurfaces(
  opts: AGUIRequestOptions,
  threadId: string,
): Promise<ThreadSurfacesProjection> {
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/threads/${encodeURIComponent(threadId)}/surfaces`),
    { headers: buildHeaders(opts.token, { Accept: 'application/json' }) },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as ThreadSurfacesProjection;
}

export async function promoteThreadSurface(
  opts: AGUIRequestOptions,
  threadId: string,
  instanceId: string,
  body?: { expectedLayoutRev?: number; size?: TileSize; pageId?: string; pageTitle?: string },
): Promise<{ ok: boolean; instanceId: string; commit: CanvasCommitValue | null }> {
  const resp = await fetch(
    buildUrl(
      opts.baseUrl ?? '',
      `/threads/${encodeURIComponent(threadId)}/surfaces/${encodeURIComponent(instanceId)}/promote`,
    ),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify(body ?? {}),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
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
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/threads/${encodeURIComponent(threadId)}/surfaces/arrange`),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify(body),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as { ok: boolean; commit: CanvasCommitValue | null };
}

export async function resetThreadSurfacesLayout(
  opts: AGUIRequestOptions,
  threadId: string,
): Promise<{ ok: boolean; commit: CanvasCommitValue }> {
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/threads/${encodeURIComponent(threadId)}/surfaces/reset-layout`),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: '{}',
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as { ok: boolean; commit: CanvasCommitValue };
}

export async function dismissThreadSurface(
  opts: AGUIRequestOptions,
  threadId: string,
  instanceId: string,
): Promise<{ ok: boolean; undoToken: string | null; commit: CanvasCommitValue | null }> {
  const resp = await fetch(
    buildUrl(
      opts.baseUrl ?? '',
      `/threads/${encodeURIComponent(threadId)}/surfaces/${encodeURIComponent(instanceId)}`,
    ),
    {
      method: 'DELETE',
      headers: buildHeaders(opts.token, { Accept: 'application/json' }),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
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
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', `/canvases/templates${suffix}`), {
    method: 'GET',
    headers: buildHeaders(opts.token, { Accept: 'application/json' }),
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as {
    templates: CanvasTemplateSummary[];
    errors: CanvasTemplateLoadError[];
  };
}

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
  },
): Promise<{ ok: boolean; templateName: string; tileCount: number; commit: CanvasCommitValue }> {
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/threads/${encodeURIComponent(threadId)}/surfaces/apply-template`),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify(body),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as {
    ok: boolean;
    templateName: string;
    tileCount: number;
    commit: CanvasCommitValue;
  };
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
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/threads/${encodeURIComponent(threadId)}/surfaces/save-template`),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify(body),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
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
  const resp = await fetch(
    buildUrl(
      opts.baseUrl ?? '',
      `/canvases/templates/${encodeURIComponent(name)}?scope=${encodeURIComponent(scope)}`,
    ),
    {
      method: 'DELETE',
      headers: buildHeaders(opts.token, { Accept: 'application/json' }),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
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
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/threads/${encodeURIComponent(threadId)}/surfaces/pages`),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify(body),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as { ok: boolean; page: CanvasPage; commit: CanvasCommitValue };
}

export async function renameThreadCanvasPage(
  opts: AGUIRequestOptions,
  threadId: string,
  pageId: string,
  title: string,
): Promise<{ ok: boolean; page: CanvasPage; commit: CanvasCommitValue | null }> {
  const resp = await fetch(
    buildUrl(
      opts.baseUrl ?? '',
      `/threads/${encodeURIComponent(threadId)}/surfaces/pages/${encodeURIComponent(pageId)}`,
    ),
    {
      method: 'PATCH',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify({ title }),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as { ok: boolean; page: CanvasPage; commit: CanvasCommitValue | null };
}

export async function reorderThreadCanvasPages(
  opts: AGUIRequestOptions,
  threadId: string,
  body: { pageOrder: string[]; expectedLayoutRev?: number },
): Promise<{ ok: boolean; commit: CanvasCommitValue | null }> {
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/threads/${encodeURIComponent(threadId)}/surfaces/pages/reorder`),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify(body),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as { ok: boolean; commit: CanvasCommitValue | null };
}

export async function removeThreadCanvasPage(
  opts: AGUIRequestOptions,
  threadId: string,
  pageId: string,
  moveTilesTo?: string,
): Promise<{ ok: boolean; commit: CanvasCommitValue }> {
  const qs = moveTilesTo ? `?moveTilesTo=${encodeURIComponent(moveTilesTo)}` : '';
  const resp = await fetch(
    buildUrl(
      opts.baseUrl ?? '',
      `/threads/${encodeURIComponent(threadId)}/surfaces/pages/${encodeURIComponent(pageId)}${qs}`,
    ),
    {
      method: 'DELETE',
      headers: buildHeaders(opts.token, { Accept: 'application/json' }),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as { ok: boolean; commit: CanvasCommitValue };
}

export async function moveThreadSurfaceToPage(
  opts: AGUIRequestOptions,
  threadId: string,
  instanceId: string,
  body: { targetPageId: string; targetPageTitle?: string },
): Promise<{ ok: boolean; instanceId: string; pageId: string; commit: CanvasCommitValue | null }> {
  const resp = await fetch(
    buildUrl(
      opts.baseUrl ?? '',
      `/threads/${encodeURIComponent(threadId)}/surfaces/${encodeURIComponent(instanceId)}/move-page`,
    ),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify(body),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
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
  const resp = await fetch(
    buildUrl(
      opts.baseUrl ?? '',
      `/threads/${encodeURIComponent(threadId)}/surfaces/${encodeURIComponent(instanceId)}/restore`,
    ),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify({ undoToken }),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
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
  confirmation?: import('./types').ToolConfirmationPayload;
}> {
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/threads/${encodeURIComponent(threadId)}/surface-action`),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify(body),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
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
    confirmation?: import('./types').ToolConfirmationPayload;
  };
}

export async function postCanvasPresence(
  opts: AGUIRequestOptions,
  threadId: string,
  body: { activePageId?: string | null; focusedInstanceId?: string | null },
): Promise<void> {
  const resp = await fetch(
    buildUrl(opts.baseUrl ?? '', `/threads/${encodeURIComponent(threadId)}/canvas/presence`),
    {
      method: 'POST',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify(body),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
}

export async function patchThreadSurfaceData(
  opts: AGUIRequestOptions,
  threadId: string,
  instanceId: string,
  patch: Record<string, unknown>,
): Promise<{ ok: boolean; instanceId: string; contentRev: number; commit?: CanvasCommitValue }> {
  const resp = await fetch(
    buildUrl(
      opts.baseUrl ?? '',
      `/threads/${encodeURIComponent(threadId)}/surfaces/${encodeURIComponent(instanceId)}/data`,
    ),
    {
      method: 'PATCH',
      headers: buildHeaders(opts.token, {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      }),
      body: JSON.stringify({ patch }),
    },
  );
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new HttpStatusError(resp.status, await readErrorDetail(resp));
  return (await resp.json()) as {
    ok: boolean;
    instanceId: string;
    contentRev: number;
    commit?: CanvasCommitValue;
  };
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

function contextPath(suffix: string, threadId?: string, params = new URLSearchParams()): string {
  if (threadId) params.set('threadId', threadId);
  return `/context${suffix}${params.size ? `?${params}` : ''}`;
}

async function contextRequest(
  opts: AGUIRequestOptions,
  path: string,
  init: RequestInit = {},
  headers?: Record<string, string>,
  acceptConflict = false,
): Promise<Response> {
  const response = await fetch(buildUrl(opts.baseUrl ?? '', path), {
    ...init,
    headers: buildHeaders(opts.token, headers),
  });
  if (response.status === 401 || response.status === 403) throw new UnauthorizedError();
  if (!response.ok && !(acceptConflict && response.status === 409)) {
    throw new HttpStatusError(response.status, await readErrorDetail(response));
  }
  return response;
}

export async function fetchContext(opts: AGUIRequestOptions, threadId?: string): Promise<ContextSnapshot> {
  return (await contextRequest(opts, contextPath('', threadId))).json();
}

export class InstructionsConflict extends Error {
  constructor(readonly currentRevision: string, readonly content: string) {
    super('Agent instructions changed.');
  }
}

export async function patchContextInstructions(
  opts: AGUIRequestOptions, content: string, expectedRevision?: string, threadId?: string,
): Promise<{ content: string; revision: string }> {
  const response = await contextRequest(opts, contextPath('/instructions', threadId), {
    method: 'PATCH',
    body: JSON.stringify({ content, expectedRevision }),
  }, { 'Content-Type': 'application/json' }, true);
  const result = await response.json();
  if (response.status === 409) throw new InstructionsConflict(result.currentRevision, result.content);
  return result;
}

export async function uploadContextFile(
  opts: AGUIRequestOptions, file: File, threadId?: string, onConflict: 'rename' | 'replace' | 'error' = 'rename',
): Promise<ContextFileEntry> {
  const path = contextPath('/uploads', threadId, new URLSearchParams({ filename: file.name, onConflict }));
  return (await contextRequest(opts, path, { method: 'POST', body: file })).json();
}

export async function deleteContextUpload(opts: AGUIRequestOptions, name: string, threadId?: string): Promise<void> {
  await contextRequest(opts, contextPath(`/uploads/${encodeURIComponent(name)}`, threadId), { method: 'DELETE' });
}

function contextFilePath(kind: 'uploads' | 'artifacts', name: string, threadId?: string): string {
  return contextPath(`/${kind}/${name.split('/').map(encodeURIComponent).join('/')}`, threadId);
}

export async function fetchContextFileBlob(
  opts: AGUIRequestOptions, kind: 'uploads' | 'artifacts', name: string, threadId?: string,
): Promise<Blob> {
  return (await contextRequest(opts, contextFilePath(kind, name, threadId))).blob();
}

export async function fetchContextFileText(
  opts: AGUIRequestOptions, kind: 'uploads' | 'artifacts', name: string, threadId?: string,
): Promise<string> {
  const response = await contextRequest(opts, contextFilePath(kind, name, threadId));
  const reader = response.body?.getReader();
  if (!reader) return '';
  const decoder = new TextDecoder();
  let available = 512 * 1024;
  let text = '';
  try {
    while (available > 0) {
      const { done, value } = await reader.read();
      if (done) break;
      if (value.byteLength <= available) {
        text += decoder.decode(value, { stream: true });
        available -= value.byteLength;
      } else {
        // Trim any incomplete trailing UTF-8 multibyte sequence at the truncation cut.
        let end = available;
        let cont = 0;
        while (end > 0 && (value[end - 1] & 0xc0) === 0x80) {
          end -= 1;
          cont += 1;
        }
        if (end > 0) {
          const lead = value[end - 1];
          const expected =
            (lead & 0x80) === 0 ? 1
            : (lead & 0xe0) === 0xc0 ? 2
            : (lead & 0xf0) === 0xe0 ? 3
            : (lead & 0xf8) === 0xf0 ? 4
            : 1;
          if (cont + 1 < expected) {
            end -= 1;
          }
        }
        text += decoder.decode(value.subarray(0, end), { stream: false });
        return text;
      }
    }
    return text + decoder.decode();
  } finally {
    await reader.cancel();
    reader.releaseLock();
  }
}
