import type {
  A2UIComponent,
  AGUIEvent,
  AskUserPrompt,
  InterruptPrompt,
  NoticeCategory,
  StatusChip,
  TranscriptItem,
  UsageTotals,
  WireMessage,
} from '../types';

export interface StreamToolBuffer {
  id: string;
  name: string;
  args: string;
}

export interface ReducerState {
  items: TranscriptItem[];
  isRunning: boolean;
  runStartedAtMs: number | null;
  pendingInterrupts: InterruptPrompt[];
  pendingAskUser: AskUserPrompt | null;
  usage: UsageTotals;
  statusChips: StatusChip[];
  wireMessages: WireMessage[];
  activeTextId: string | null;
  activeReasoningId: string | null;
  activeToolId: string | null;
  streamAssistantText: string;
  streamAssistantMsgId: string | null;
  streamToolCalls: Map<string, StreamToolBuffer>;
  hasError: boolean;
}

export interface ReducerCallbacks {
  onAnnounce?: (msg: string) => void;
  onStatusChips?: (chips: StatusChip[]) => void;
  now?: () => number;
  makeId?: (prefix: string) => string;
  snapshotPlain?: <T>(value: T) => T;
}

export function defaultMakeId(prefix: string): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `${prefix}-${crypto.randomUUID().slice(0, 10)}`;
  }
  return `${prefix}-${Math.random().toString(36).slice(2, 12)}`;
}

export function createEmptyUsage(): UsageTotals {
  return {
    inputTokens: 0,
    outputTokens: 0,
    totalTokens: 0,
    reasoningTokens: 0,
    cachedInputTokens: 0,
    lastInputTokens: 0,
  };
}

export function createReducerState(): ReducerState {
  return {
    items: [],
    isRunning: false,
    runStartedAtMs: null,
    pendingInterrupts: [],
    pendingAskUser: null,
    usage: createEmptyUsage(),
    statusChips: [],
    wireMessages: [],
    activeTextId: null,
    activeReasoningId: null,
    activeToolId: null,
    streamAssistantText: '',
    streamAssistantMsgId: null,
    streamToolCalls: new Map(),
    hasError: false,
  };
}

export function looksLikeToolError(content: string): boolean {
  const s = content.trimStart();
  return (
    s.startsWith('Error:') ||
    s.startsWith('ToolError:') ||
    s.startsWith('Denied:') ||
    s.startsWith('Cancelled')
  );
}

export function applyJsonPatch(
  doc: Record<string, unknown>,
  ops: Array<Record<string, unknown>>,
): Record<string, unknown> {
  const result = structuredClone(doc);
  for (const opItem of ops) {
    const op = typeof opItem.op === 'string' ? opItem.op : '';
    const path = typeof opItem.path === 'string' ? opItem.path : '';
    if (!path.startsWith('/')) continue;
    const tokens = path
      .slice(1)
      .split('/')
      .map((seg) => seg.replaceAll('~1', '/').replaceAll('~0', '~'));
    if (tokens.length === 0) continue;

    let parent: unknown = result;
    for (let i = 0; i < tokens.length - 1; i++) {
      const seg = tokens[i];
      if (Array.isArray(parent) && /^\d+$/.test(seg)) {
        parent = parent[Number(seg)];
      } else if (parent && typeof parent === 'object') {
        const obj = parent as Record<string, unknown>;
        if (!(seg in obj) || typeof obj[seg] !== 'object' || obj[seg] === null) {
          obj[seg] = {};
        }
        parent = obj[seg];
      } else {
        parent = null;
        break;
      }
    }
    if (!parent || typeof parent !== 'object') continue;
    const leaf = tokens[tokens.length - 1];
    const value = opItem.value !== undefined ? structuredClone(opItem.value) : undefined;

    if (op === 'add' || op === 'replace') {
      if (Array.isArray(parent)) {
        if (leaf === '-') {
          parent.push(value);
        } else if (/^\d+$/.test(leaf)) {
          const idx = Number(leaf);
          if (op === 'add') parent.splice(idx, 0, value);
          else if (idx >= 0 && idx < parent.length) parent[idx] = value;
        }
      } else {
        (parent as Record<string, unknown>)[leaf] = value;
      }
    } else if (op === 'remove') {
      if (Array.isArray(parent) && /^\d+$/.test(leaf)) {
        const idx = Number(leaf);
        if (idx >= 0 && idx < parent.length) parent.splice(idx, 1);
      } else {
        delete (parent as Record<string, unknown>)[leaf];
      }
    }
  }
  return result;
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
      state.streamAssistantMsgId = String(ev.messageId ?? makeId('asst'));
      break;
    case 'TEXT_MESSAGE_CONTENT':
    case 'TEXT_MESSAGE_CHUNK':
      state.streamAssistantMsgId ??= String(ev.messageId ?? makeId('asst'));
      state.streamAssistantText += String(ev.delta ?? '');
      break;
    case 'TOOL_CALL_START': {
      const id = String(ev.toolCallId ?? makeId('tool'));
      state.streamToolCalls.set(id, {
        id,
        name: String(ev.toolCallName ?? 'tool'),
        args: '',
      });
      break;
    }
    case 'TOOL_CALL_ARGS': {
      const id = String(ev.toolCallId ?? '');
      const entry = state.streamToolCalls.get(id);
      if (entry) entry.args += String(ev.delta ?? '');
      break;
    }
    case 'TOOL_CALL_CHUNK': {
      const id = String(ev.toolCallId ?? state.activeToolId ?? makeId('tool'));
      let entry = state.streamToolCalls.get(id);
      if (!entry) {
        entry = { id, name: String(ev.toolCallName ?? 'tool'), args: '' };
        state.streamToolCalls.set(id, entry);
      }
      if (typeof ev.delta === 'string') entry.args += ev.delta;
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

export function accumulateUsage(state: ReducerState, raw: unknown): void {
  if (!raw || typeof raw !== 'object') return;
  const u = raw as Record<string, unknown>;
  const inTok = Number(u.inputTokens ?? u.input_tokens ?? 0) || 0;
  const outTok = Number(u.outputTokens ?? u.output_tokens ?? 0) || 0;
  const totTok = Number(u.totalTokens ?? u.total_tokens ?? inTok + outTok) || 0;
  const reasonTok = Number(u.reasoningTokens ?? u.reasoning_tokens ?? 0) || 0;
  const cacheTok = Number(u.cachedInputTokens ?? u.cached_input_tokens ?? 0) || 0;
  state.usage = {
    inputTokens: state.usage.inputTokens + inTok,
    outputTokens: state.usage.outputTokens + outTok,
    totalTokens: state.usage.totalTokens + totTok,
    reasoningTokens: state.usage.reasoningTokens + reasonTok,
    cachedInputTokens: state.usage.cachedInputTokens + cacheTok,
    lastInputTokens: inTok > 0 ? inTok : state.usage.lastInputTokens,
  };
}

export function addNotice(
  state: ReducerState,
  text: string,
  level: 'info' | 'warning' | 'error' = 'info',
  category: NoticeCategory = 'system',
  makeId: (prefix: string) => string = defaultMakeId,
): void {
  state.items.push({ kind: 'notice', id: makeId('notice'), text, level, category });
}

export function settleInFlightItems(state: ReducerState, now: () => number = Date.now): void {
  const ts = now();
  for (const item of state.items) {
    if (item.kind === 'assistant' && !item.done) item.done = true;
    else if (item.kind === 'reasoning' && !item.done) {
      item.done = true;
      item.endedAtMs ??= ts;
    } else if (item.kind === 'tool' && item.status === 'running') {
      item.argsComplete = true;
      item.endedAtMs ??= ts;
      item.status = 'done';
    }
  }
}

export function applyAguiEvent(
  state: ReducerState,
  ev: AGUIEvent,
  cb: ReducerCallbacks = {},
): void {
  const now = cb.now ?? Date.now;
  const makeId = cb.makeId ?? defaultMakeId;
  const snapshotPlain = cb.snapshotPlain ?? (<T>(v: T) => v);

  switch (ev.type) {
    case 'RUN_STARTED':
      state.isRunning = true;
      state.hasError = false;
      state.runStartedAtMs ??= now();
      state.pendingInterrupts = [];
      return;

    case 'RUN_FINISHED': {
      state.pendingAskUser = null;
      state.isRunning = false;
      state.runStartedAtMs = null;
      flushAssistantWireTurn(state, makeId);
      settleInFlightItems(state, now);
      accumulateUsage(state, ev.usage);
      const outcome = ev.outcome as Record<string, unknown> | undefined;
      if (outcome && Array.isArray(outcome.interrupts) && outcome.interrupts.length > 0) {
        state.pendingInterrupts = (outcome.interrupts as Array<Record<string, unknown>>).map(
          (intr) => ({
            id: String(intr.id ?? makeId('intr')),
            reason: typeof intr.reason === 'string' ? intr.reason : null,
            message: String(intr.message ?? `Approval required (${intr.id})`),
            toolCallId: typeof intr.toolCallId === 'string' ? intr.toolCallId : null,
            metadata:
              intr.metadata && typeof intr.metadata === 'object'
                ? (intr.metadata as Record<string, unknown>)
                : null,
          }),
        );
        cb.onAnnounce?.('Tool approval requested');
      } else if (outcome && outcome.type === 'cancelled') {
        addNotice(state, 'Run cancelled', 'warning', 'system', makeId);
      } else {
        cb.onAnnounce?.('Response complete');
      }
      return;
    }

    case 'RUN_ERROR': {
      state.pendingAskUser = null;
      state.isRunning = false;
      state.hasError = true;
      state.runStartedAtMs = null;
      flushAssistantWireTurn(state, makeId);
      settleInFlightItems(state, now);
      accumulateUsage(state, ev.usage);
      const code = typeof ev.code === 'string' && ev.code ? ` (${ev.code})` : '';
      addNotice(state, `Error${code}: ${String(ev.message ?? 'Run failed')}`, 'error', 'system', makeId);
      cb.onAnnounce?.('Run failed with an error');
      return;
    }

    case 'TEXT_MESSAGE_START': {
      const id = String(ev.messageId ?? makeId('msg'));
      state.activeTextId = id;
      if (!state.items.some((it) => it.id === id)) {
        state.items.push({
          kind: 'assistant', id, text: '', done: false,
          ...(ev.runId && { perfRunId: ev.runId }),
        });
      }
      return;
    }

    case 'TEXT_MESSAGE_CONTENT':
    case 'TEXT_MESSAGE_CHUNK': {
      const id = String(ev.messageId ?? state.activeTextId ?? makeId('msg'));
      state.activeTextId = id;
      const delta = String(ev.delta ?? '');
      let item = state.items.find((it) => it.id === id && it.kind === 'assistant');
      if (!item) {
        item = {
          kind: 'assistant', id, text: '', done: false,
          ...(ev.runId && { perfRunId: ev.runId }),
        };
        state.items.push(item);
      }
      if (item.kind === 'assistant' && delta) {
        item.text += delta;
      }
      return;
    }

    case 'TEXT_MESSAGE_END': {
      const id = String(ev.messageId ?? state.activeTextId ?? '');
      if (state.activeTextId === id) state.activeTextId = null;
      const item = state.items.find((it) => it.id === id && it.kind === 'assistant');
      if (item && item.kind === 'assistant') item.done = true;
      return;
    }

    case 'REASONING_START':
    case 'REASONING_MESSAGE_START': {
      const id = String(ev.messageId ?? makeId('reason'));
      state.activeReasoningId = id;
      if (!state.items.some((it) => it.id === id)) {
        state.items.push({
          kind: 'reasoning',
          id,
          text: '',
          done: false,
          startedAtMs: typeof ev.timestamp === 'number' ? ev.timestamp : now(),
        });
      }
      return;
    }

    case 'REASONING_MESSAGE_CONTENT':
    case 'REASONING_MESSAGE_CHUNK': {
      const id = String(ev.messageId ?? state.activeReasoningId ?? makeId('reason'));
      state.activeReasoningId = id;
      const delta = String(ev.delta ?? '');
      let item = state.items.find((it) => it.id === id && it.kind === 'reasoning');
      if (!item) {
        item = {
          kind: 'reasoning',
          id,
          text: '',
          done: false,
          startedAtMs: typeof ev.timestamp === 'number' ? ev.timestamp : now(),
        };
        state.items.push(item);
      }
      if (item.kind === 'reasoning' && delta) {
        item.text += delta;
      }
      return;
    }

    case 'REASONING_MESSAGE_END':
    case 'REASONING_END': {
      const id = String(ev.messageId ?? state.activeReasoningId ?? '');
      if (state.activeReasoningId === id) state.activeReasoningId = null;
      const item = state.items.find((it) => it.id === id && it.kind === 'reasoning');
      if (item && item.kind === 'reasoning') {
        item.done = true;
        item.endedAtMs = typeof ev.timestamp === 'number' ? ev.timestamp : now();
      }
      return;
    }

    case 'TOOL_CALL_START': {
      const id = String(ev.toolCallId ?? makeId('tool'));
      state.activeToolId = id;
      if (!state.items.some((it) => it.id === id)) {
        state.items.push({
          kind: 'tool',
          id,
          name: String(ev.toolCallName ?? 'tool'),
          argsRaw: '',
          argsComplete: false,
          result: null,
          status: 'running',
          startedAtMs: now(),
          subagentRunId: typeof ev.subagentRunId === 'string' ? ev.subagentRunId : null,
        });
      }
      return;
    }

    case 'TOOL_CALL_ARGS': {
      const id = String(ev.toolCallId ?? state.activeToolId ?? makeId('tool'));
      const delta = String(ev.delta ?? '');
      let item = state.items.find((it) => it.id === id && it.kind === 'tool');
      if (!item) {
        item = {
          kind: 'tool',
          id,
          name: 'tool',
          argsRaw: '',
          argsComplete: false,
          result: null,
          status: 'running',
          startedAtMs: now(),
        };
        state.items.push(item);
      }
      if (item.kind === 'tool' && delta) {
        item.argsRaw += delta;
      }
      return;
    }

    case 'TOOL_CALL_CHUNK': {
      const id = String(ev.toolCallId ?? state.activeToolId ?? makeId('tool'));
      state.activeToolId = id;
      let item = state.items.find((it) => it.id === id && it.kind === 'tool');
      if (!item) {
        item = {
          kind: 'tool',
          id,
          name: String(ev.toolCallName ?? 'tool'),
          argsRaw: '',
          argsComplete: false,
          result: null,
          status: 'running',
          startedAtMs: now(),
          subagentRunId: typeof ev.subagentRunId === 'string' ? ev.subagentRunId : null,
        };
        state.items.push(item);
      }
      if (item.kind === 'tool' && typeof ev.delta === 'string') {
        item.argsRaw += ev.delta;
      }
      return;
    }

    case 'TOOL_CALL_END': {
      const id = String(ev.toolCallId ?? state.activeToolId ?? '');
      const item = state.items.find((it) => it.id === id && it.kind === 'tool');
      if (item && item.kind === 'tool') item.argsComplete = true;
      return;
    }

    case 'TOOL_CALL_RESULT': {
      const id = String(ev.toolCallId ?? makeId('tool'));
      const content = String(ev.content ?? '');
      const ts = now();
      let item = state.items.find((it) => it.id === id && it.kind === 'tool');
      if (!item) {
        item = {
          kind: 'tool',
          id,
          name: 'tool',
          argsRaw: '',
          argsComplete: true,
          result: content,
          status: looksLikeToolError(content) ? 'error' : 'done',
          startedAtMs: ts,
          endedAtMs: ts,
        };
        state.items.push(item);
      } else if (item.kind === 'tool') {
        item.argsComplete = true;
        item.result = content;
        item.endedAtMs = ts;
        item.status = looksLikeToolError(content) ? 'error' : 'done';
      }
      return;
    }

    case 'ACTIVITY_SNAPSHOT': {
      const activityType = String(ev.activityType ?? '');
      const msgId = String(ev.messageId ?? makeId('act'));
      const content =
        ev.content && typeof ev.content === 'object'
          ? (ev.content as Record<string, unknown>)
          : { value: ev.content };

      if (activityType === 'ara.status') {
        const rawChips = Array.isArray(content.chips) ? content.chips : [];
        const chips = rawChips.filter(
          (c): c is StatusChip =>
            Boolean(c && typeof c === 'object' && typeof (c as StatusChip).label === 'string'),
        );
        state.statusChips = chips;
        cb.onStatusChips?.(chips);
        return;
      }

      if (activityType === 'a2ui') {
        const nextItem: TranscriptItem = {
          kind: 'a2ui',
          id: msgId,
          title: typeof content.title === 'string' ? content.title : null,
          components: Array.isArray(content.components)
            ? (content.components as A2UIComponent[])
            : [],
          data:
            content.data && typeof content.data === 'object'
              ? (content.data as Record<string, unknown>)
              : {},
          raw: structuredClone(content),
        };
        const idx = state.items.findIndex((it) => it.id === msgId);
        if (idx >= 0) {
          if (ev.replace !== false) state.items[idx] = nextItem;
        } else {
          state.items.push(nextItem);
        }
        return;
      }

      if (activityType === 'mcp-apps') {
        const nextItem: TranscriptItem = {
          kind: 'mcp-app',
          id: msgId,
          resourceUri: String(content.resourceUri ?? content.resource_uri ?? 'ui://app'),
          toolInput:
            content.toolInput && typeof content.toolInput === 'object'
              ? (content.toolInput as Record<string, unknown>)
              : {},
          result:
            content.result && typeof content.result === 'object'
              ? (content.result as Record<string, unknown>)
              : {},
          serverId: typeof content.serverId === 'string' ? content.serverId : null,
        };
        const idx = state.items.findIndex((it) => it.id === msgId);
        if (idx >= 0) {
          if (ev.replace !== false) state.items[idx] = nextItem;
        } else {
          state.items.push(nextItem);
        }
        return;
      }

      if (activityType === 'compaction') {
        addNotice(state, 'Context compacted', 'info', 'compaction', makeId);
      }
      return;
    }

    case 'ACTIVITY_DELTA': {
      const msgId = String(ev.messageId ?? '');
      const existing = state.items.find((it) => it.id === msgId && it.kind === 'a2ui');
      if (existing && existing.kind === 'a2ui' && Array.isArray(ev.patch)) {
        const plainRaw = snapshotPlain(existing.raw) as Record<string, unknown>;
        const patched = applyJsonPatch(
          plainRaw,
          ev.patch as Array<Record<string, unknown>>,
        );
        existing.raw = patched;
        existing.title = typeof patched.title === 'string' ? patched.title : null;
        existing.components = Array.isArray(patched.components)
          ? (patched.components as A2UIComponent[])
          : [];
        existing.data =
          patched.data && typeof patched.data === 'object'
            ? (patched.data as Record<string, unknown>)
            : {};
        existing.patchedAtMs = now();
      }
      return;
    }

    case 'MESSAGES_SNAPSHOT': {
      state.items = [];
      state.pendingInterrupts = [];
      state.pendingAskUser = null;
      const msgs = Array.isArray(ev.messages) ? (ev.messages as WireMessage[]) : [];
      state.wireMessages = structuredClone(msgs);
      for (const msg of msgs) {
        if (msg.role === 'user' && msg.content) {
          state.items.push({ kind: 'user', id: msg.id, text: String(msg.content) });
        } else if (msg.role === 'assistant') {
          for (const tc of msg.toolCalls ?? []) {
            state.items.push({
              kind: 'tool',
              id: tc.id,
              name: tc.function.name,
              argsRaw: tc.function.arguments,
              argsComplete: true,
              result: null,
              status: 'done',
            });
          }
          if (msg.content) {
            state.items.push({
              kind: 'assistant',
              id: msg.id,
              text: String(msg.content),
              done: true,
            });
          }
        } else if (msg.role === 'tool' && msg.toolCallId) {
          const existing = state.items.find(
            (it) => it.id === msg.toolCallId && it.kind === 'tool',
          );
          if (existing && existing.kind === 'tool') {
            const res = String(msg.content ?? '');
            existing.result = res;
            existing.status = looksLikeToolError(res) ? 'error' : 'done';
          }
        }
      }
      return;
    }

    case 'CUSTOM': {
      if (ev.name === 'ara.ask_user' && ev.value && typeof ev.value === 'object') {
        state.pendingAskUser = ev.value as AskUserPrompt;
        cb.onAnnounce?.(state.pendingAskUser.approval_tool ? 'Tool approval requested' : 'Ara asked a question');
      } else if (ev.name === 'ara.ask_user_resolved') {
        const id = (ev.value as { request_id?: string } | null)?.request_id;
        if (id && state.pendingAskUser?.request_id === id) state.pendingAskUser = null;
      } else if (ev.name === 'ara.notice' && ev.value && typeof ev.value === 'object') {
        const val = ev.value as Record<string, unknown>;
        const text = String(val.text ?? '').trim();
        const lvl = String(val.level ?? 'info');
        const level = lvl === 'warning' || lvl === 'error' ? lvl : 'info';
        if (text) addNotice(state, text, level, 'system', makeId);
      }
      return;
    }

    case 'SUBAGENT_STARTED': {
      const desc =
        typeof ev.description === 'string' && ev.description ? `: ${ev.description}` : '';
      addNotice(
        state,
        `Subagent started — ${String(ev.name ?? 'agent')}${desc}`,
        'info',
        'subagent',
        makeId,
      );
      return;
    }

    case 'SUBAGENT_FINISHED':
      addNotice(
        state,
        `Subagent finished (${String(ev.subagentRunId ?? '')})`,
        'info',
        'subagent',
        makeId,
      );
      return;

    case 'SUBAGENT_ERROR':
      addNotice(
        state,
        `Subagent error (${String(ev.subagentRunId ?? '')}): ${String(ev.message ?? '')}`,
        'error',
        'subagent',
        makeId,
      );
      return;
  }
}
