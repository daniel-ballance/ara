import type { AGUIEvent, QueuedPrompt, SessionSummary, ThreadSnapshotResponse, UserContentPart } from '../types';
import { type AGUIRequestOptions, readErrorDetail, request, requireAuthorization, requireSuccess } from './http';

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
  const resp = await request(opts, suffix, {
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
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
  const resp = await request(opts, '/sessions', {
    method: 'POST',
    headers: {
    'Content-Type': 'application/json',
    Accept: 'application/json',
    },
    body: JSON.stringify(body),
  });
  requireAuthorization(resp);
  if (resp.status === 404 || resp.status === 405) return null;
  await requireSuccess(resp, true);
  const data = (await resp.json()) as { summary?: SessionSummary };
  return data?.summary?.session_id ? data.summary : null;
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
  const resp = await request(opts, `/sessions/${encodeURIComponent(sessionId)}`, {
    method: 'PATCH',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(patch),
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
  const data = (await resp.json()) as { summary: SessionSummary };
  return data.summary;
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
  const resp = await request(opts, '/sessions/fork', {
    method: 'POST',
    headers: {
    'Content-Type': 'application/json',
    Accept: 'application/json',
    },
    body: JSON.stringify(body),
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
  return (await resp.json()) as { summary: SessionSummary; snapshot: AGUIEvent };
}

export async function deleteSession(
  opts: AGUIRequestOptions,
  sessionId: string,
): Promise<{ ok: boolean; status: number; detail?: string }> {
  const resp = await request(opts, `/sessions/${encodeURIComponent(sessionId)}`, {
    method: 'DELETE',
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  if (resp.ok) return { ok: true, status: resp.status };
  return { ok: false, status: resp.status, detail: await readErrorDetail(resp) };
}

// ── Server-owned threads, replay, queue, compact, export, worktree ────────

export async function fetchThreadSnapshot(
  opts: AGUIRequestOptions,
  threadId: string,
  signal?: AbortSignal,
): Promise<ThreadSnapshotResponse> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/snapshot`, {
    headers: { Accept: 'application/json' },
    signal,
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
  return (await resp.json()) as ThreadSnapshotResponse;
}

export async function cancelThreadRun(opts: AGUIRequestOptions, threadId: string): Promise<void> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/cancel`, {
    method: 'POST',
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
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
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/queue`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(payload),
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
  const data = (await resp.json()) as { entry: QueuedPrompt };
  return data.entry;
}

export async function patchThreadQueueItem(
  opts: AGUIRequestOptions,
  threadId: string,
  entryId: string,
  patch: { text?: string; kind?: 'steer' | 'followUp' },
): Promise<QueuedPrompt> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/queue/${encodeURIComponent(entryId)}`, {
    method: 'PATCH',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(patch),
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
  const data = (await resp.json()) as { entry: QueuedPrompt };
  return data.entry;
}

export async function deleteThreadQueueItem(
  opts: AGUIRequestOptions,
  threadId: string,
  entryId: string,
): Promise<void> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/queue/${encodeURIComponent(entryId)}`, {
    method: 'DELETE',
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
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
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/compact`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(focus ? { focus } : {}),
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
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
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/worktree`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(branch ? { branch } : {}),
  });
  requireAuthorization(resp);
  await requireSuccess(resp);
  return (await resp.json()) as { thread_id: string; worktree_path: string; branch: string };
}

export async function exportThreadBlob(
  opts: AGUIRequestOptions,
  threadId: string,
  format: 'html' | 'jsonl' = 'html',
): Promise<{ blob: Blob; filename: string }> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/export?format=${format}`);
  requireAuthorization(resp);
  await requireSuccess(resp);
  const blob = await resp.blob();
  const ext = format === 'jsonl' ? 'jsonl' : 'html';
  return { blob, filename: `ara-${threadId.slice(0, 12)}.${ext}` };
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
  const resp = await request(opts, `/ask-user/${encodeURIComponent(requestId)}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify({
      answers: payload.answers,
      custom_answers: payload.custom_answers ?? {},
      cancelled: Boolean(payload.cancelled),
    }),
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
}
