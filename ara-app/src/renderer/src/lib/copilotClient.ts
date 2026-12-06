import type { AraAppBridge, AraStreamEvent } from '../../../shared/ipc';

export async function ensureCopilotSession(
  bridge: AraAppBridge,
  currentThreadId: string | null,
  moduleLabel: string,
): Promise<string | null> {
  if (currentThreadId) return currentThreadId;
  const sess = await bridge.request<{ session_id?: string; id?: string }>({
    method: 'POST',
    path: '/sessions',
    body: { title: `Copilot (${moduleLabel})` },
  });
  return sess.data?.session_id || sess.data?.id || null;
}

export function streamCopilotTurn(options: {
  bridge: AraAppBridge;
  threadId: string;
  userMsgId: string;
  promptWithContext: string;
  onDelta: (delta: string) => void;
  onError: (message: string) => void;
  onDone: () => void;
}): () => void {
  return options.bridge.streamChat(
    {
      threadId: options.threadId,
      runId: `run-${Date.now()}`,
      state: {},
      messages: [{ id: options.userMsgId, role: 'user', content: options.promptWithContext }],
      tools: [],
      context: [],
      forwardedProps: {},
    },
    (ev: AraStreamEvent) => {
      if (ev.kind === 'event' && ev.data && typeof ev.data === 'object') {
        const rec = ev.data as Record<string, unknown>;
        if (rec.type === 'TEXT_MESSAGE_CONTENT' && typeof rec.delta === 'string') {
          options.onDelta(rec.delta);
        } else if (rec.type === 'RUN_ERROR' && typeof rec.message === 'string') {
          options.onError(`Error: ${rec.message}`);
        }
      } else if (ev.kind === 'error') {
        options.onError(ev.error || 'Stream error.');
        options.onDone();
      } else if (ev.kind === 'done') {
        options.onDone();
      }
    },
  );
}
