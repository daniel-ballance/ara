import type { AGUIEvent, ClientPerfBatch, InterruptDecision, PermissionMode, QueuedPrompt, ReasoningEffort, UserContentPart, WireMessage } from '../types';
import { type AGUIRequestOptions, ThreadRunRequestError, readErrorDetail, request, requireAuthorization, requireSuccess } from './http';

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
    clientId?: string;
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
  if (payload.clientId) body.clientId = payload.clientId;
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

  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/runs`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
      ...(payload.traceparent ? { traceparent: payload.traceparent } : {}),
    },
    body: JSON.stringify(body),
  });
  requireAuthorization(resp);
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
  await request({ baseUrl, token }, '/telemetry/client', {
    method: 'POST',
    keepalive: true,
    redirect: 'error',
    credentials: 'omit',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(batch),
  });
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
  const resp = await request(opts, `/threads/events?${query}`, {
    headers: {
      Accept: 'text/event-stream',
      ...(afterSeq > 0 ? { 'Last-Event-ID': String(afterSeq) } : {}),
    },
    signal,
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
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

  const resp = await request(opts, '/ag-ui', {
    method: 'POST',
    headers: {
    'Content-Type': 'application/json',
    Accept: 'text/event-stream',
    ...(params.traceparent ? { traceparent: params.traceparent } : {}),
    },
    body: JSON.stringify(payload),
    signal: params.signal,
  });

  requireAuthorization(resp);
  await requireSuccess(resp);

  yield* parseSseStream(resp, params.signal);
}

export async function* streamCommand(
  opts: AGUIRequestOptions,
  command: string,
  signal?: AbortSignal,
  threadId?: string | null,
): AsyncGenerator<AGUIEvent> {
  const resp = await request(opts, '/commands', {
    method: 'POST',
    headers: {
    'Content-Type': 'application/json',
    Accept: 'text/event-stream',
    },
    body: JSON.stringify({ command, ...(threadId ? { threadId } : {}) }),
    signal,
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
  yield* parseSseStream(resp, signal);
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
  const resp = await request(opts, '/a2ui/action', {
    method: 'POST',
    headers: {
    'Content-Type': 'application/json',
    Accept: 'text/event-stream',
    },
    body: JSON.stringify(payload),
    signal,
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  yield* parseSseStream(resp, signal);
}
