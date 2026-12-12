import { ASK_USER_EVENT_NAME, ASK_USER_RESOLVED_EVENT_NAME, NOTICE_EVENT_NAME, USER_SUBMITTED_EVENT_NAME } from '@ara/ui/protocol';
import type { AGUIEvent, AskUserPrompt, TranscriptItem, WireMessage } from '@ara/ui/protocol/events';

export interface ChatTranscriptState {
  items: TranscriptItem[];
  askUser: AskUserPrompt | null;
  activeText: string | null;
  activeTool: string | null;
}

export function emptyTranscript(): ChatTranscriptState {
  return { items: [], askUser: null, activeText: null, activeTool: null };
}

function upsert(state: ChatTranscriptState, item: TranscriptItem): TranscriptItem[] {
  return state.items.some(({ id, kind }) => id === item.id && kind === item.kind)
    ? state.items.map((existing) => existing.id === item.id && existing.kind === item.kind ? item : existing)
    : [...state.items, item];
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function toolResult(value: unknown): string {
  return typeof value === 'string' ? value : JSON.stringify(value ?? '');
}

function toolError(content: string): boolean {
  if (/^(error|cancelled)\b/i.test(content)) return true;
  try {
    const result = JSON.parse(content);
    return result?.isError === true || result?.ok === false;
  } catch {
    return false;
  }
}

function updateText(state: ChatTranscriptState, event: AGUIEvent): ChatTranscriptState {
  const id = text(event.messageId) || state.activeText || `text-${state.items.length}`;
  const current = state.items.find((item) => item.kind === 'assistant' && item.id === id);
  const done = event.type === 'TEXT_MESSAGE_END';
  if (done && !current) return state;
  const previous = current?.kind === 'assistant' ? current.text : '';
  const delta = text(event.delta);
  return {
    ...state,
    activeText: done ? null : id,
    items: upsert(state, { kind: 'assistant', id, text: previous + delta, done }),
  };
}

function updateTool(state: ChatTranscriptState, event: AGUIEvent): ChatTranscriptState {
  const id = text(event.toolCallId) || state.activeTool || `tool-${state.items.length}`;
  const current = state.items.find((item) => item.kind === 'tool' && item.id === id);
  const previous = current?.kind === 'tool' ? current : {
    kind: 'tool' as const, id, name: 'Tool', argsRaw: '', argsComplete: false, result: null, status: 'running' as const,
  };
  const returned = event.type === 'TOOL_CALL_RESULT';
  const ended = event.type === 'TOOL_CALL_END';
  const result = returned ? toolResult(event.content ?? event.result) : previous.result;
  return {
    ...state,
    activeTool: ended || returned ? (state.activeTool === id ? null : state.activeTool) : id,
    items: upsert(state, {
      ...previous, name: text(event.toolCallName) || previous.name,
      argsRaw: previous.argsRaw + text(event.delta),
      argsComplete: ended || returned || previous.argsComplete,
      result,
      status: returned ? (event.error || toolError(result ?? '') ? 'error' : 'done') : previous.status,
    }),
  };
}

function messageText(content: WireMessage['content']): string {
  return Array.isArray(content)
    ? content.flatMap((part) => part.type === 'text' ? [part.text] : []).join('\n')
    : text(content);
}

function fromSnapshot(messages: WireMessage[]): ChatTranscriptState {
  let state = emptyTranscript();
  for (const msg of messages) {
    const content = messageText(msg.content);
    if (msg.role === 'user' || (msg.role === 'assistant' && content)) {
      const item: TranscriptItem = msg.role === 'user'
        ? { kind: 'user', id: msg.id, text: content }
        : { kind: 'assistant', id: msg.id, text: content, done: true };
      state = { ...state, items: upsert(state, item) };
    }
    for (const call of msg.toolCalls ?? []) {
      state = updateTool(state, { type: 'TOOL_CALL_START', toolCallId: call.id, toolCallName: call.function.name });
      state = updateTool(state, { type: 'TOOL_CALL_ARGS', toolCallId: call.id, delta: call.function.arguments });
      state = updateTool(state, { type: 'TOOL_CALL_END', toolCallId: call.id });
    }
    if (msg.role === 'tool' && msg.toolCallId) {
      state = updateTool(state, { type: 'TOOL_CALL_RESULT', toolCallId: msg.toolCallId, content });
    }
  }
  return state;
}

export function reduceChat(state: ChatTranscriptState, event: AGUIEvent): ChatTranscriptState {
  switch (event.type) {
    case 'MESSAGES_SNAPSHOT':
      return fromSnapshot(Array.isArray(event.messages) ? event.messages as WireMessage[] : []);
    case 'TEXT_MESSAGE_START':
    case 'TEXT_MESSAGE_CONTENT':
    case 'TEXT_MESSAGE_CHUNK':
    case 'TEXT_MESSAGE_END':
      return updateText(state, event);
    case 'TOOL_CALL_START':
    case 'TOOL_CALL_ARGS':
    case 'TOOL_CALL_END':
    case 'TOOL_CALL_RESULT':
      return updateTool(state, event);
    case 'RUN_FINISHED':
    case 'RUN_ERROR': {
      const failed = event.type === 'RUN_ERROR';
      const items: TranscriptItem[] = state.items.map((item) => {
        if (item.kind === 'assistant' && !item.done) return { ...item, done: true };
        if (item.kind === 'tool' && item.status === 'running') return { ...item, status: failed ? 'error' : 'done' };
        return item;
      });
      if (failed) items.push({
        kind: 'notice', id: `error-${event.runId ?? items.length}`, level: 'error',
        text: text(event.message) || 'Ara could not complete the turn.',
      });
      return { items, activeText: null, activeTool: null, askUser: null };
    }
    case 'CUSTOM': {
      if (event.name === NOTICE_EVENT_NAME) {
        const notice = event.value as { id?: unknown; text?: unknown; level?: unknown } | null;
        const message = text(notice?.text).trim();
        if (!message) return state;
        const level = notice?.level === 'warning' || notice?.level === 'error' ? notice.level : 'info';
        return {
          ...state,
          items: upsert(state, {
            kind: 'notice', id: text(notice?.id) || `notice-${state.items.length}`, level, text: message,
          }),
        };
      }
      if (event.name === USER_SUBMITTED_EVENT_NAME) {
        const value = event.value as { messageId?: string; content?: WireMessage['content'] } | undefined;
        if (value?.messageId) return {
          ...state,
          items: upsert(state, { kind: 'user', id: value.messageId, text: messageText(value.content) }),
        };
      }
      const value = event.value as Partial<AskUserPrompt> | null;
      if (event.name === ASK_USER_EVENT_NAME && typeof value?.request_id === 'string' && Array.isArray(value.questions)) {
        return state.askUser?.request_id === value.request_id ? state : { ...state, askUser: value as AskUserPrompt };
      }
      if (event.name === ASK_USER_RESOLVED_EVENT_NAME && value?.request_id && value.request_id === state.askUser?.request_id) {
        return { ...state, askUser: null };
      }
      return state;
    }
    default:
      return state;
  }
}
