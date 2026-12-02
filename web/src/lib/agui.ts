import type {
  AGUIEvent,
  HealthResponse,
  InterruptDecision,
  ModelChoice,
  PermissionMode,
  ReasoningEffort,
  SessionSummary,
  WireMessage,
} from './types';

export interface AGUIRequestOptions {
  baseUrl?: string;
  token?: string | null;
}

export class UnauthorizedError extends Error {
  constructor(message = 'Authentication required') {
    super(message);
    this.name = 'UnauthorizedError';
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

export async function fetchHealth(opts: AGUIRequestOptions): Promise<HealthResponse> {
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', '/health'), {
    headers: buildHeaders(opts.token, { Accept: 'application/json' }),
  });
  if (resp.status === 401 || resp.status === 403) {
    throw new UnauthorizedError();
  }
  if (!resp.ok) {
    throw new Error(await readErrorDetail(resp));
  }
  return (await resp.json()) as HealthResponse;
}

export async function fetchSessions(
  opts: AGUIRequestOptions,
  params?: { all?: boolean; query?: string },
): Promise<SessionSummary[]> {
  const qs = new URLSearchParams();
  if (params?.all) qs.set('all', 'true');
  if (params?.query?.trim()) qs.set('query', params.query.trim());
  const suffix = qs.toString() ? `/sessions?${qs.toString()}` : '/sessions';
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', suffix), {
    headers: buildHeaders(opts.token, { Accept: 'application/json' }),
  });
  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
  const data = (await resp.json()) as { sessions?: SessionSummary[] };
  return data.sessions ?? [];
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
): Promise<{ summary: SessionSummary; snapshot: AGUIEvent }> {
  const body: Record<string, string> = {};
  if (sessionId) body.session_id = sessionId;
  if (title) body.title = title;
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
  params?: { query?: string; limit?: number },
): Promise<string[]> {
  const qs = new URLSearchParams();
  if (params?.query?.trim()) qs.set('q', params.query.trim());
  if (params?.limit) qs.set('limit', String(params.limit));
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
  if (!resp.ok) throw new Error(await readErrorDetail(resp));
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

async function* parseSseStream(
  response: Response,
  signal?: AbortSignal,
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

export async function* streamAguiRun(
  opts: AGUIRequestOptions,
  params: {
    threadId: string;
    runId: string;
    messages: WireMessage[];
    resume?: InterruptDecision[];
    signal?: AbortSignal;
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
    forwardedProps: {},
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
    }),
    body: JSON.stringify(payload),
    signal: params.signal,
  });

  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) {
    throw new Error(await readErrorDetail(resp));
  }

  yield* parseSseStream(resp, params.signal);
}

export async function* streamCommand(
  opts: AGUIRequestOptions,
  command: string,
  signal?: AbortSignal,
): AsyncGenerator<AGUIEvent> {
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', '/commands'), {
    method: 'POST',
    headers: buildHeaders(opts.token, {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    }),
    body: JSON.stringify({ command }),
    signal,
  });

  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) {
    throw new Error(await readErrorDetail(resp));
  }

  yield* parseSseStream(resp, signal);
}

export async function* streamBackgroundEvents(
  opts: AGUIRequestOptions,
  threadId: string,
  signal?: AbortSignal,
): AsyncGenerator<AGUIEvent> {
  const qs = new URLSearchParams({ thread_id: threadId });
  const resp = await fetch(buildUrl(opts.baseUrl ?? '', `/events?${qs.toString()}`), {
    method: 'GET',
    headers: buildHeaders(opts.token, { Accept: 'text/event-stream' }),
    signal,
  });

  if (resp.status === 401 || resp.status === 403) throw new UnauthorizedError();
  if (!resp.ok) {
    throw new Error(await readErrorDetail(resp));
  }

  yield* parseSseStream(resp, signal);
}
