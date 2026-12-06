import {
  A2UI_ACTIVITY_TYPE,
  A2UI_OPERATIONS_KEY,
  applyA2UIOperations,
  type A2UIMessage,
} from '../a2ui';
import { parseWireUserContent } from '../attachments';
import type {
  AGUIEvent,
  AskUserPrompt,
  CanvasCommitValue,
  CanvasLayout,
  CanvasPage,
  InterruptPrompt,
  NoticeCategory,
  StatusChip,
  SurfaceRecord,
  ThreadSurfacesProjection,
  TranscriptItem,
  UsageTotals,
  WireMessage,
} from '../types';

export interface CanvasSliceState {
  canvasRev: number;
  canvasNeedsResync: boolean;
  canvasDraftBaselines: Record<string, Record<string, unknown>>;
  canvasLayout: CanvasLayout;
  surfacesById: Record<string, SurfaceRecord>;
}

function normalizeCanvasLayout(raw: CanvasLayout | null | undefined): CanvasLayout {
  if (!raw) {
    return {
      order: [],
      pages: [{ id: 'main', title: 'Main', order: [] }],
      layoutRev: 0,
      userArranged: false,
    };
  }
  const order = Array.isArray(raw.order) ? [...raw.order] : [];
  const rawPages = Array.isArray(raw.pages) ? raw.pages : [];
  const pages: CanvasPage[] =
    rawPages.length > 0
      ? rawPages
          .filter((p): p is CanvasPage => Boolean(p && typeof p.id === 'string'))
          .map((p) => ({
            id: p.id,
            title: typeof p.title === 'string' && p.title.trim() ? p.title : p.id,
            order: Array.isArray(p.order) ? [...p.order] : [],
          }))
      : [{ id: 'main', title: 'Main', order: [...order] }];
  const safePages = pages.length > 0 ? pages : [{ id: 'main', title: 'Main', order: [...order] }];
  return {
    order,
    pages: safePages,
    layoutRev: typeof raw.layoutRev === 'number' ? raw.layoutRev : 0,
    userArranged: Boolean(raw.userArranged),
  };
}

export function createEmptyCanvasSlice(): CanvasSliceState {
  return {
    canvasRev: 0,
    canvasNeedsResync: false,
    canvasDraftBaselines: {},
    canvasLayout: normalizeCanvasLayout(null),
    surfacesById: {},
  };
}

export function hydrateCanvasProjection(
  slice: CanvasSliceState,
  proj: ThreadSurfacesProjection | null | undefined,
): void {
  if (!proj) {
    slice.canvasRev = 0;
    slice.canvasNeedsResync = false;
    slice.canvasDraftBaselines = {};
    slice.canvasLayout = normalizeCanvasLayout(null);
    slice.surfacesById = {};
    return;
  }
  if (!Number.isSafeInteger(proj.canvasRev) || proj.canvasRev < slice.canvasRev) return;
  const map: Record<string, SurfaceRecord> = {};
  const baselines: CanvasSliceState["canvasDraftBaselines"] = {};
  for (const rec of proj.surfaces ?? []) {
    if (rec && typeof rec.instanceId === 'string') {
      map[rec.instanceId] = mergeCanvasRecord(slice, rec, baselines);
    }
  }
  slice.canvasRev = typeof proj.canvasRev === 'number' ? proj.canvasRev : 0;
  slice.canvasLayout = normalizeCanvasLayout(proj.layout);
  slice.surfacesById = map;
  slice.canvasDraftBaselines = baselines;
  slice.canvasNeedsResync = false;
}

/**
 * Apply an authoritative `ara.canvas.commit` event idempotently.
 * Returns `'applied'`, `'duplicate'` (already included in `canvasRev`), or `'gap'`
 * (caller should resync from `GET /threads/{id}/surfaces`).
 */
const SURFACE_ACTION_PREFIX = '[[ara:surface-action ';

export interface ParsedSurfaceActionPrompt {
  instanceId: string;
  surfaceId: string;
  title: string;
  actionId: string;
  label: string;
  mode: 'turn' | 'steer';
}

export function parseSurfaceActionPrompt(content: string): ParsedSurfaceActionPrompt | null {
  if (!content.startsWith(SURFACE_ACTION_PREFIX)) return null;
  const header = content.split(/\r?\n/, 1)[0];
  if (!header.endsWith(']]')) return null;
  const jsonPart = header.slice(SURFACE_ACTION_PREFIX.length, -2).trim();
  try {
    const parsed = JSON.parse(jsonPart) as Record<string, unknown>;
    if (!parsed || typeof parsed !== 'object') return null;
    const actionId = typeof parsed.actionId === 'string' ? parsed.actionId : '';
    const surfaceId = typeof parsed.surfaceId === 'string' ? parsed.surfaceId : '';
    if (!actionId && !surfaceId) return null;
    return {
      instanceId: typeof parsed.instanceId === 'string' ? parsed.instanceId : '',
      surfaceId,
      title: typeof parsed.title === 'string' && parsed.title ? parsed.title : surfaceId || 'Surface',
      actionId,
      label: typeof parsed.label === 'string' && parsed.label ? parsed.label : actionId || 'Action',
      mode: parsed.mode === 'steer' ? 'steer' : 'turn',
    };
  } catch {
    return null;
  }
}

export function updateCanvasDraft(
  slice: CanvasSliceState, instanceId: string, dataModel: Record<string, unknown>,
): void {
  const rec = slice.surfacesById[instanceId];
  if (!rec || rec.placement === 'removed' || rec.payload.kind !== 'a2ui') return;
  if (!Object.hasOwn(slice.canvasDraftBaselines, instanceId)) {
    slice.canvasDraftBaselines[instanceId] = rec.payload.dataModel ?? {};
  }
  slice.surfacesById[instanceId] = { ...rec, payload: { ...rec.payload, dataModel } };
}

function isJsonRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function sameJson(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((value, i) => sameJson(value, b[i]));
  }
  if (!isJsonRecord(a) || !isJsonRecord(b)) return false;
  const keys = Object.keys(a);
  return keys.length === Object.keys(b).length
    && keys.every((key) => Object.hasOwn(b, key) && sameJson(a[key], b[key]));
}

function mergeDraft(baseline: unknown, local: unknown, incoming: unknown): unknown {
  if (sameJson(baseline, incoming)) return local;
  if (isJsonRecord(baseline) && isJsonRecord(local) && isJsonRecord(incoming)) {
    const keys = new Set([...Object.keys(local), ...Object.keys(incoming)]);
    const entries = [];
    for (const key of keys) {
      const own = (obj: Record<string, unknown>) => Object.hasOwn(obj, key) ? obj[key] : undefined;
      const value = mergeDraft(own(baseline), own(local), own(incoming));
      if (value !== undefined) entries.push([key, value]);
    }
    return Object.fromEntries(entries);
  }
  if (Array.isArray(baseline) && Array.isArray(local) && Array.isArray(incoming)
      && baseline.length === local.length && baseline.length === incoming.length) {
    return incoming.map((value, i) => mergeDraft(baseline[i], local[i], value));
  }
  return incoming;
}

function mergeCanvasRecord(
  slice: CanvasSliceState,
  rec: SurfaceRecord,
  baselines: CanvasSliceState['canvasDraftBaselines'],
  replaceDraft = false,
): SurfaceRecord {
  const next = structuredClone(rec);
  const id = rec.instanceId;
  const previous = slice.surfacesById[id];
  const baseline = slice.canvasDraftBaselines[id];
  if (
    replaceDraft
    || !baseline
    || previous?.payload.kind !== 'a2ui'
    || next.placement === 'removed'
    || next.payload.kind !== 'a2ui'
  ) {
    delete baselines[id];
    return next;
  }
  const incoming = next.payload.dataModel ?? {};
  baselines[id] = incoming;
  next.payload.dataModel = previous.contentRev === next.contentRev
    ? previous.payload.dataModel ?? {}
    : mergeDraft(baseline, previous.payload.dataModel ?? {}, incoming) as Record<string, unknown>;
  return next;
}

export function applyCanvasCommit(
  slice: CanvasSliceState,
  commit: CanvasCommitValue,
): 'applied' | 'duplicate' | 'gap' {
  if (!Number.isSafeInteger(commit.canvasRev)) return 'duplicate';
  if (commit.canvasRev <= slice.canvasRev) return 'duplicate';
  slice.canvasNeedsResync ||= commit.canvasRev > slice.canvasRev + 1;
  const nextMap = { ...slice.surfacesById };
  const baselines = { ...slice.canvasDraftBaselines };
  const replaceDraft = commit.op === 'update' && commit.actor === 'user';
  const changed = Array.isArray(commit.surfaces) ? [...commit.surfaces] : [];
  if (commit.surface) changed.unshift(commit.surface);
  for (const rec of changed) {
    if (rec && typeof rec.instanceId === 'string') {
      nextMap[rec.instanceId] = mergeCanvasRecord(slice, rec, baselines, replaceDraft);
    }
  }
  slice.surfacesById = nextMap;
  slice.canvasDraftBaselines = baselines;
  if (commit.layout) {
    slice.canvasLayout = normalizeCanvasLayout(commit.layout);
  }
  slice.canvasRev = commit.canvasRev;
  return slice.canvasNeedsResync ? 'gap' : 'applied';
}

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
  ops: unknown[],
): Record<string, unknown> {
  const result = structuredClone(doc);
  for (const item of ops) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) continue;
    const { op, path, value } = item as Record<string, unknown>;
    if (op !== 'add' && op !== 'replace' && op !== 'remove') continue;
    if (op !== 'remove' && value === undefined) continue;
    if (typeof path !== 'string' || !path.startsWith('/') || /~(?![01])/.test(path)) continue;
    const tokens = path
      .slice(1)
      .split('/')
      .map((seg) => seg.replaceAll('~1', '/').replaceAll('~0', '~'));
    if (tokens.some((seg) => seg === '__proto__' || seg === 'constructor' || seg === 'prototype')) continue;

    let parent: unknown = result;
    for (let i = 0; i < tokens.length - 1; i++) {
      const seg = tokens[i];
      if (Array.isArray(parent)) {
        const index = arrayIndex(seg);
        parent = index < parent.length && Object.hasOwn(parent, index) ? parent[index] : null;
      } else if (parent && typeof parent === 'object') {
        const obj = parent as Record<string, unknown>;
        if (!Object.hasOwn(obj, seg) || typeof obj[seg] !== 'object' || obj[seg] === null) {
          if (op === 'remove') {
            parent = null;
            break;
          }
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
    if (Array.isArray(parent)) {
      const index = op === 'add' && leaf === '-' ? parent.length : arrayIndex(leaf);
      if (op === 'add' && index <= parent.length) parent.splice(index, 0, structuredClone(value));
      else if (op === 'replace' && index < parent.length) parent[index] = structuredClone(value);
      else if (op === 'remove' && index < parent.length) parent.splice(index, 1);
    } else if (op === 'remove') {
      delete (parent as Record<string, unknown>)[leaf];
    } else {
      (parent as Record<string, unknown>)[leaf] = structuredClone(value);
    }
  }
  return result;
}

function arrayIndex(token: string): number {
  return /^(0|[1-9]\d*)$/.test(token) ? Number(token) : Infinity;
}

function resetStreamState(state: ReducerState): void {
  state.activeTextId = null;
  state.activeReasoningId = null;
  state.activeToolId = null;
  state.streamAssistantText = '';
  state.streamAssistantMsgId = null;
  state.streamToolCalls.clear();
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

export function accumulateUsage(state: ReducerState, raw: unknown): void {
  if (!raw || typeof raw !== 'object') return;
  const u = raw as Record<string, unknown>;
  const tokens = (value: unknown): number => {
    const count = typeof value === 'number' || typeof value === 'string' ? Number(value) : 0;
    return Number.isSafeInteger(count) && count >= 0 ? count : 0;
  };
  const add = (a: number, b: number) => Math.min(Number.MAX_SAFE_INTEGER, a + b);
  const inTok = tokens(u.inputTokens ?? u.input_tokens);
  const outTok = tokens(u.outputTokens ?? u.output_tokens);
  const totTok = tokens(u.totalTokens ?? u.total_tokens ?? add(inTok, outTok));
  const reasonTok = tokens(u.reasoningTokens ?? u.reasoning_tokens);
  const cacheTok = tokens(u.cachedInputTokens ?? u.cached_input_tokens);
  state.usage = {
    inputTokens: add(state.usage.inputTokens, inTok),
    outputTokens: add(state.usage.outputTokens, outTok),
    totalTokens: add(state.usage.totalTokens, totTok),
    reasoningTokens: add(state.usage.reasoningTokens, reasonTok),
    cachedInputTokens: add(state.usage.cachedInputTokens, cacheTok),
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
    if (item.kind === 'assistant' && !item.done) {
      item.done = true;
      item.completedAtMs ??= ts;
    } else if (item.kind === 'reasoning' && !item.done) {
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
      resetStreamState(state);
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
      resetStreamState(state);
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
      if (item && item.kind === 'assistant') {
        item.done = true;
        item.completedAtMs ??= typeof ev.timestamp === 'number' ? ev.timestamp : now();
      }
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
      state.activeToolId = id;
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
      if (state.activeToolId === id) state.activeToolId = null;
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

      if (activityType === A2UI_ACTIVITY_TYPE) {
        const rawOps = content[A2UI_OPERATIONS_KEY];
        const ops = Array.isArray(rawOps)
          ? (rawOps.filter((op) => op && typeof op === 'object') as A2UIMessage[])
          : [];
        if (ops.length === 0) return;

        const idx = state.items.findIndex((it) => it.id === msgId && it.kind === 'a2ui');
        const existing = idx >= 0 && state.items[idx].kind === 'a2ui' ? state.items[idx] : null;
        const hasCreate = ops.some((op) => 'createSurface' in op && Boolean(op.createSurface));
        // Per AG-UI schema, `replace === false` preserves an already-created surface when another
        // `createSurface` arrives; incremental non-create batches still apply onto the live surface.
        if (existing && ev.replace === false && hasCreate) return;
        const baseSurface = existing && !hasCreate ? existing.surface : null;
        const nextSurface = applyA2UIOperations(baseSurface, msgId, ops);

        if (nextSurface.deleted) {
          if (idx >= 0) state.items.splice(idx, 1);
          return;
        }

        const nextItem: TranscriptItem = {
          kind: 'a2ui',
          id: msgId,
          surface: nextSurface,
          patchedAtMs: existing ? now() : null,
        };
        if (idx >= 0) {
          state.items[idx] = nextItem;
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
      return;
    }

    case 'MESSAGES_SNAPSHOT': {
      resetStreamState(state);
      state.items = [];
      state.pendingInterrupts = [];
      state.pendingAskUser = null;
      const msgs = Array.isArray(ev.messages) ? (ev.messages as WireMessage[]) : [];
      state.wireMessages = structuredClone(msgs);
      for (const msg of msgs) {
        if (msg.role === 'user' && msg.content) {
          const parsed = parseWireUserContent(msg.content);
          const parsedAction =
            parsed.attachments.length === 0 ? parseSurfaceActionPrompt(parsed.text) : null;
          if (parsedAction) {
            state.items.push({
              kind: 'surface-action',
              id: msg.id,
              ...parsedAction,
            });
          } else if (parsed.text || parsed.attachments.length > 0) {
            state.items.push({
              kind: 'user',
              id: msg.id,
              text: parsed.text,
              ...(parsed.attachments.length > 0 ? { attachments: parsed.attachments } : {}),
            });
          }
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
        } else {
          const rec = msg as unknown as Record<string, unknown>;
          const actType = rec.activityType ?? rec.activity_type;
          if (actType === A2UI_ACTIVITY_TYPE && rec.content && typeof rec.content === 'object') {
            const rawOps = (rec.content as Record<string, unknown>)[A2UI_OPERATIONS_KEY];
            const ops = Array.isArray(rawOps)
              ? (rawOps.filter((op) => op && typeof op === 'object') as A2UIMessage[])
              : [];
            if (ops.length > 0) {
              const sid = String(rec.id ?? '');
              const surface = applyA2UIOperations(null, sid, ops);
              if (!surface.deleted) {
                state.items.push({ kind: 'a2ui', id: sid, surface, patchedAtMs: null });
              }
            }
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
        const noticeId = typeof val.id === 'string' && val.id.trim() ? val.id.trim() : null;
        if (text) {
          if (noticeId && state.items.some((it) => it.kind === 'notice' && it.id === noticeId)) {
            return;
          }
          state.items.push({
            kind: 'notice',
            id: noticeId ?? makeId('notice'),
            text,
            level,
            category: 'system',
          });
        }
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
