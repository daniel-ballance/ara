import type { AGUIEvent, WireMessage } from '../types';
import type { ReducerState } from './reducer';

export function defaultMakeId(prefix: string): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `${prefix}-${crypto.randomUUID().slice(0, 10)}`;
  }
  return `${prefix}-${Math.random().toString(36).slice(2, 12)}`;
}

export function flushAssistantWireTurn(
  state: ReducerState,
  makeId: (prefix: string) => string = defaultMakeId,
): void {
  if (!state.streamAssistantText && state.streamToolCalls.size === 0) return;
  const msg: WireMessage = {
    id: state.streamAssistantMsgId ?? makeId('asst'),
    role: 'assistant',
    content: state.streamAssistantText || null,
  };
  if (state.streamToolCalls.size > 0) {
    msg.toolCalls = Array.from(state.streamToolCalls.values()).map((tc) => ({
      id: tc.id,
      type: 'function',
      function: { name: tc.name, arguments: tc.args },
    }));
  }
  state.wireMessages.push(msg);
  state.streamAssistantText = '';
  state.streamAssistantMsgId = null;
  state.streamToolCalls.clear();
}

export function recordWireEvent(
  state: ReducerState,
  ev: AGUIEvent,
  makeId: (prefix: string) => string = defaultMakeId,
): void {
  switch (ev.type) {
    case 'TEXT_MESSAGE_START':
      state.streamAssistantMsgId = String(ev.messageId ?? state.activeTextId ?? makeId('asst'));
      break;
    case 'TEXT_MESSAGE_CONTENT':
    case 'TEXT_MESSAGE_CHUNK':
      state.streamAssistantMsgId ??= String(ev.messageId ?? state.activeTextId ?? makeId('asst'));
      state.streamAssistantText += String(ev.delta ?? '');
      break;
    case 'TOOL_CALL_START': {
      const id = String(ev.toolCallId ?? state.activeToolId ?? makeId('tool'));
      state.streamToolCalls.set(id, {
        id,
        name: String(ev.toolCallName ?? 'tool'),
        args: '',
      });
      break;
    }
    case 'TOOL_CALL_ARGS':
    case 'TOOL_CALL_CHUNK': {
      const id = String(ev.toolCallId ?? state.activeToolId ?? makeId('tool'));
      let entry = state.streamToolCalls.get(id);
      if (!entry) {
        entry = { id, name: String(ev.toolCallName ?? 'tool'), args: '' };
        state.streamToolCalls.set(id, entry);
      }
      const delta = ev.type === 'TOOL_CALL_ARGS' ? String(ev.delta ?? '') : ev.delta;
      if (typeof delta === 'string') entry.args += delta;
      break;
    }
    case 'TOOL_CALL_RESULT': {
      flushAssistantWireTurn(state, makeId);
      state.wireMessages.push({
        id: String(ev.messageId ?? makeId('toolres')),
        role: 'tool',
        toolCallId: String(ev.toolCallId ?? ''),
        content: String(ev.content ?? ''),
      });
      break;
    }
  }
}
