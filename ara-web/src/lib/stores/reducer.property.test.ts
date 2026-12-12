import { ASK_USER_EVENT_NAME, ASK_USER_RESOLVED_EVENT_NAME, CANVAS_COMMIT_EVENT_NAME, NOTICE_EVENT_NAME, SURFACE_ACTION_PREFIX, SURFACE_ACTION_SUFFIX, THREAD_STATUS_EVENT_NAME } from '../protocol';
import fc from 'fast-check';
import { expect, it } from 'vitest';
import {
  BASIC_CATALOG_ID,
  MAX_ARRAY_INDEX,
  applyA2UIOperations,
  setJsonPointer,
} from '../a2ui';
import type { AGUIEvent, CanvasCommitValue, SurfaceRecord, ThreadSnapshotResponse } from '../types';
import {
  accumulateUsage,
  applyAguiEvent,
  applyCanvasCommit,
  applyJsonPatch,
  createEmptyCanvasSlice,
  createReducerState,
  hydrateCanvasProjection,
  updateCanvasDraft,
  parseSurfaceActionPrompt,
  recordWireEvent,
  settleInFlightItems,
} from './reducer';
import { ThreadStore } from './thread.svelte';

const options = { numRuns: 100, seed: 42 };
const shortText = fc.string({ maxLength: 16 });
const json = fc.jsonValue({ maxDepth: 2 });
const patchOp = fc.constantFrom('add', 'replace', 'remove');
const document = fc.record({ array: fc.array(json, { maxLength: 5 }), value: json });
const token = fc.oneof(shortText, fc.constantFrom('~0', '~1', '-', '0', '-1', '1.5', '99999999999999999999'));
const pointer = fc.oneof(
  shortText,
  fc.tuple(fc.constantFrom('array', 'value', 'missing'), fc.array(token, { maxLength: 3 }))
    .map(([root, tokens]) => '/' + [root, ...tokens].join('/')),
);

function prototypeDescriptors(prototype: object) {
  return Reflect.ownKeys(prototype).map((key) => {
    const descriptor = Object.getOwnPropertyDescriptor(prototype, key)!;
    return [key, descriptor.enumerable, descriptor.configurable, descriptor.writable,
      descriptor.value, descriptor.get, descriptor.set];
  });
}

it('patches a clone and decodes escaped property names', () => {
  fc.assert(fc.property(document, json, (doc, value) => {
    const before = structuredClone(doc);
    const patched = applyJsonPatch(doc, [{ op: 'add', path: '/a~1b~0c', value }]);
    expect(doc).toEqual(before);
    expect(patched).toEqual({ ...before, 'a/b~c': value });
  }), options);
});

it('rejects reserved pointer segments at the root and within containers', () => {
  fc.assert(fc.property(document, patchOp, json, (doc, op, value) => {
    const beforeObject = prototypeDescriptors(Object.prototype);
    const beforeArray = prototypeDescriptors(Array.prototype);
    for (const key of ['__proto__', 'constructor', 'prototype']) {
      for (const prefix of ['', '/nested', '/array']) {
        const input = { ...doc, nested: { [key]: { existing: true } } };
        for (const path of [`${prefix}/${key}`, `/nested/${key}/existing`]) {
          const patched = applyJsonPatch(input, [{ op, path, value }]);
          expect(Object.getPrototypeOf(patched)).toBe(Object.prototype);
          expect(patched).toEqual(input);
        }
      }
    }
    for (const [prototype, before] of [[Object.prototype, beforeObject], [Array.prototype, beforeArray]] as const) {
      const after = prototypeDescriptors(prototype);
      expect(after).toHaveLength(before.length);
      after.forEach((descriptor, row) => descriptor.forEach((value, field) => {
        expect(value).toBe(before[row][field]);
      }));
    }
  }), options);
});

it('ignores malformed operation entries amid arbitrary JSON patches', () => {
  const operation = fc.oneof(fc.record({ op: patchOp, path: pointer, value: json }), json);
  fc.assert(fc.property(document, fc.array(operation, { maxLength: 12 }), (doc, ops) => {
    const before = structuredClone(doc);
    expect(() => applyJsonPatch(doc, ops)).not.toThrow();
    expect(doc).toEqual(before);
  }), options);
});

it('handles pointer traversal through array metadata without throwing', () => {
  fc.assert(fc.property(document, patchOp, json, (doc, op, value) => {
    for (const path of ['/array/length', '/array/length/child']) {
      expect(applyJsonPatch(doc, [{ op, path, value }])).toEqual(doc);
    }
  }), options);
});

it('skips unsupported operations before traversing their paths', () => {
  fc.assert(fc.property(document, shortText, (doc, key) => {
    expect(applyJsonPatch(doc, [{ op: 'unknown', path: `/missing/${key}` }])).toEqual(doc);
  }), options);
});

const ask: AGUIEvent = {
  type: 'CUSTOM', name: ASK_USER_EVENT_NAME,
  value: { request_id: 'question', questions: [{ question: 'Continue?' }] },
};
const resolved: AGUIEvent = {
  type: 'CUSTOM', name: ASK_USER_RESOLVED_EVENT_NAME, value: { request_id: 'question' },
};
const activity: AGUIEvent = {
  type: 'ACTIVITY_SNAPSHOT', activityType: 'a2ui', messageId: 'surface',
  content: { data: { count: 0 } },
};
const snapshot: AGUIEvent = {
  type: 'MESSAGES_SNAPSHOT', messages: [{ role: 'user', id: 'saved', content: 'Saved prompt' }],
};
const interrupt: AGUIEvent = {
  type: 'RUN_FINISHED', outcome: { type: 'interrupt', interrupts: [{ id: 'approval', message: 'Approve?' }] },
};
const terminal = fc.constantFrom<AGUIEvent>(
  { type: 'RUN_FINISHED' }, { type: 'RUN_FINISHED', outcome: { type: 'cancelled' } },
  interrupt, { type: 'RUN_ERROR', message: 'Failed' },
);

const streamEvent: fc.Arbitrary<AGUIEvent> = fc.oneof(
  fc.constantFrom(ask, resolved, snapshot, activity),
  fc.record({ type: fc.constant('ACTIVITY_DELTA'), messageId: fc.constant('surface'),
    patch: fc.integer().map((value) => [{ op: 'replace', path: '/data/count', value }]) }),
  fc.record({
    type: fc.constantFrom('TEXT_MESSAGE_START', 'TEXT_MESSAGE_CONTENT', 'TEXT_MESSAGE_CHUNK',
      'TEXT_MESSAGE_END', 'REASONING_START', 'REASONING_MESSAGE_CONTENT',
      'REASONING_MESSAGE_CHUNK', 'REASONING_END'),
    messageId: fc.constantFrom('a', 'b', undefined),
    delta: shortText,
  }),
  fc.record({
    type: fc.constantFrom('TOOL_CALL_START', 'TOOL_CALL_ARGS', 'TOOL_CALL_CHUNK', 'TOOL_CALL_END',
      'TOOL_CALL_RESULT'),
    toolCallId: fc.constantFrom('tool-a', 'tool-b', undefined),
    delta: shortText,
    content: shortText,
  }),
);
const run = fc.tuple(fc.array(streamEvent, { maxLength: 18 }), terminal);

function replay(events: AGUIEvent[], state = createReducerState()) {
  let id = 0;
  const makeId = (prefix: string) => `${prefix}-generated-${++id}`;
  for (const event of events) {
    applyAguiEvent(state, event, { makeId, now: () => 42 });
    recordWireEvent(state, event, makeId);
  }
  return state;
}

function assertSettled(state: ReturnType<typeof createReducerState>) {
  for (const item of state.items) {
    if (item.kind === 'assistant' || item.kind === 'reasoning') expect(item.done).toBe(true);
    if (item.kind === 'tool') {
      expect(item.status).not.toBe('running');
      expect(item.argsComplete).toBe(true);
    }
  }
}

it('settles transcript, run state, and approvals across multiple terminal outcomes', () => {
  fc.assert(fc.property(fc.array(run, { minLength: 1, maxLength: 3 }), (runs) => {
    const state = createReducerState();
    for (const [events, end] of runs) {
      applyAguiEvent(state, { type: 'RUN_STARTED' }, { now: () => 42 });
      expect(state.hasError).toBe(false);
      expect(state.pendingInterrupts).toEqual([]);
      replay([...events, end], state);
      expect(state).toMatchObject({
        isRunning: false, runStartedAtMs: null, pendingAskUser: null, streamAssistantText: '',
        hasError: end.type === 'RUN_ERROR',
      });
      expect(state.pendingInterrupts.map(({ id }) => id)).toEqual(end === interrupt ? ['approval'] : []);
      expect(state.streamToolCalls.size).toBe(0);
      assertSettled(state);
      const finished = structuredClone(state.items);
      settleInFlightItems(state, () => 84);
      expect(state.items).toEqual(finished);
    }
  }), options);
});

it.each([
  ['TEXT_MESSAGE_START', 'messageId', 'activeTextId'],
  ['REASONING_START', 'messageId', 'activeReasoningId'],
  ['TOOL_CALL_START', 'toolCallId', 'activeToolId'],
  ['TEXT_MESSAGE_START', 'messageId', 'streamAssistantMsgId'],
] as const)('clears %s cursor %s (%s) at terminal events', (type, key, cursor) => {
  fc.assert(fc.property(shortText, terminal, (id, end) => {
    const state = replay([{ type: 'RUN_STARTED' }, { type, [key]: id }, end]);
    expect(state[cursor]).toBeNull();
  }), options);
});

it('discards pre-snapshot stream buffers and cursors', () => {
  fc.assert(fc.property(shortText, (delta) => {
    const state = replay([
      { type: 'RUN_STARTED' },
      { type: 'TEXT_MESSAGE_CONTENT', messageId: 'stale', delta: `old:${delta}` },
      { type: 'REASONING_START', messageId: 'thought' },
      { type: 'TOOL_CALL_START', toolCallId: 'stale-tool' },
      snapshot,
      { type: 'TEXT_MESSAGE_CONTENT', delta: 'fresh' },
      { type: 'RUN_FINISHED' },
    ]);
    expect(state.items.filter(({ kind }) => kind === 'assistant')).toEqual([
      expect.objectContaining({ id: expect.not.stringMatching(/^stale$/), text: 'fresh', done: true }),
    ]);
    expect(state.wireMessages).toEqual([
      { role: 'user', id: 'saved', content: 'Saved prompt' },
      expect.objectContaining({ role: 'assistant', content: 'fresh' }),
    ]);
    expect(state.wireMessages[1].toolCalls).toBeUndefined();
  }), options);
});

it('records implicit tool arguments against the active call', () => {
  fc.assert(fc.property(shortText, (delta) => {
    const args = JSON.stringify({ input: delta });
    const state = replay([
      { type: 'RUN_STARTED' },
      { type: 'TOOL_CALL_START', toolCallId: 'call', toolCallName: 'tool' },
      { type: 'TOOL_CALL_ARGS', delta: args },
      { type: 'TOOL_CALL_END' },
      { type: 'TOOL_CALL_RESULT', toolCallId: 'call', content: 'ok' },
      { type: 'RUN_FINISHED' },
    ]);
    expect(state.items).toContainEqual(expect.objectContaining({ id: 'call', argsRaw: args, status: 'done' }));
    expect(state.wireMessages[0].toolCalls?.[0].function.arguments).toBe(args);
  }), options);
});

it('keeps an interleaved tool cursor until that call ends', () => {
  fc.assert(fc.property(shortText, (delta) => {
    const state = replay([
      { type: 'TOOL_CALL_START', toolCallId: 'first' },
      { type: 'TOOL_CALL_START', toolCallId: 'second' },
      { type: 'TOOL_CALL_END', toolCallId: 'first' },
      { type: 'TOOL_CALL_ARGS', delta },
    ]);
    expect(state.activeToolId).toBe('second');
    applyAguiEvent(state, { type: 'TOOL_CALL_END' });
    expect(state.activeToolId).toBeNull();
  }), options);
});

const usageKey = fc.constantFrom(
  'inputTokens', 'outputTokens', 'totalTokens', 'reasoningTokens', 'cachedInputTokens',
  'input_tokens', 'output_tokens', 'total_tokens', 'reasoning_tokens', 'cached_input_tokens',
);
it.each([
  ['negative', fc.integer({ max: -1 })],
  ['non-finite', fc.constantFrom(Infinity, -Infinity, NaN, 'Infinity', '1e400')],
  ['non-coercible', fc.constant({ toString: 'invalid' })],
  ['overflowing', fc.constant(Number.MAX_VALUE)],
  ['JSON', json],
] as const)('keeps usage counters finite and nonnegative with %s fields', (_, values) => {
  fc.assert(fc.property(usageKey, values, (key, value) => {
    const state = createReducerState();
    accumulateUsage(state, { [key]: value });
    accumulateUsage(state, { [key]: value });
    for (const count of Object.values(state.usage)) {
      expect(Number.isFinite(count) && count >= 0).toBe(true);
    }
  }), options);
});

const notice = (seq: number, text: string): AGUIEvent => ({
  type: 'CUSTOM', name: NOTICE_EVENT_NAME, value: { text }, seq,
});
const notices = (thread: ThreadStore) => thread.items.flatMap((i) => i.kind === 'notice' ? [i.text] : []);

it('ignores stale sequence numbers and accepts a restarted journal', () => {
  fc.assert(fc.property(fc.array(fc.integer({ min: 1, max: 8 }), { minLength: 1, maxLength: 20 }), (seqs) => {
    const thread = new ThreadStore('project', 'thread');
    let high = 0;
    const expected: string[] = [];
    seqs.forEach((seq, index) => {
      const label = `event-${index}`;
      thread.applyEvent(notice(seq, label));
      if (seq > high) {
        expected.push(label);
        high = seq;
      }
    });
    expect(notices(thread)).toEqual(expected);
    thread.resetSequence();
    thread.applyEvent(notice(1, 'restarted'));
    expect(notices(thread)).toEqual([...expected, 'restarted']);
  }), options);
});

it('replays buffered events above the snapshot watermark exactly once', async () => {
  await fc.assert(fc.asyncProperty(
    fc.integer({ min: 2, max: 8 }), fc.array(fc.integer({ min: 1, max: 16 }), { maxLength: 20 }),
    async (watermark, seqs) => {
      const thread = new ThreadStore('project', 'thread');
      let resolve!: (snapshot: ThreadSnapshotResponse) => void;
      const promise = new Promise<ThreadSnapshotResponse>((finish) => { resolve = finish; });
      const pending = thread.hydrate(promise);
      // Deliberately duplicate the live event and replay shuffled stale/fresh events
      // while the HTTP snapshot is in flight.
      thread.applyEvent(notice(watermark, 'duplicate'));
      const expected = ['snapshot'];
      let high = watermark;
      seqs.forEach((seq, index) => {
        const label = `buffered-${index}`;
        thread.applyEvent(notice(seq, label));
        if (seq > high) {
          expected.push(label);
          high = seq;
        }
      });
      resolve({
        threadId: 'thread', lastSeq: watermark, status: 'running', summary: null, snapshot,
        liveEvents: [notice(watermark, 'snapshot')], pendingAskUser: null, pendingInterrupts: [], queue: [],
      });
      await pending;
      thread.applyEvent(notice(high, 'duplicate-after'));
      thread.applyEvent(notice(high + 1, 'fresh-after'));
      expect(thread.hydrated).toBe(true);
      expect(notices(thread)).toEqual([...expected, 'fresh-after']);
    },
  ), options);
});

it('records streamed messages through ThreadStore for the next request', () => {
  fc.assert(fc.property(shortText, (text) => {
    const thread = new ThreadStore('project', 'thread');
    thread.applyEvent({ type: 'RUN_STARTED' });
    thread.applyEvent({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'reply', delta: `reply:${text}` });
    thread.applyEvent({ type: 'RUN_FINISHED' });
    expect(thread.wireMessages).toEqual([{ id: 'reply', role: 'assistant', content: `reply:${text}` }]);
  }), options);
});

it('hydrates the error state from the snapshot status', async () => {
  await fc.assert(fc.asyncProperty(fc.boolean(), fc.boolean(), async (hadError, hasError) => {
    const thread = new ThreadStore('project', 'thread');
    if (hadError) thread.applyEvent({ type: 'RUN_ERROR' });
    await thread.hydrate(Promise.resolve({
      threadId: 'thread', lastSeq: 1, status: hasError ? 'error' : 'idle',
      summary: null, snapshot, liveEvents: [], pendingAskUser: null, pendingInterrupts: [], queue: [],
    }));
    expect(thread.hasError).toBe(hasError);
  }), options);
});

it('deduplicates ara.notice events by trimmed non-empty id while keeping unkeyed notices', () => {
  const noticeSpec = fc.record({
    id: fc.oneof(
      fc.constant(undefined),
      fc.constant(''),
      fc.constant('   '),
      fc.constantFrom('n1', ' n1 ', 'n2', 'n3'),
    ),
    text: shortText.map((t) => `msg:${t}`),
    level: fc.constantFrom('info', 'warning', 'error', 'unknown'),
  });
  fc.assert(fc.property(fc.array(noticeSpec, { minLength: 1, maxLength: 20 }), (specs) => {
    const seenIds = new Set<string>();
    const expectedTexts: string[] = [];
    const events: AGUIEvent[] = [];
    for (const spec of specs) {
      events.push({
        type: 'CUSTOM',
        name: NOTICE_EVENT_NAME,
        value: { text: spec.text, level: spec.level, ...(spec.id !== undefined ? { id: spec.id } : {}) },
      });
      const trimmedId = typeof spec.id === 'string' && spec.id.trim() ? spec.id.trim() : null;
      const trimmedText = spec.text.trim();
      if (trimmedId) {
        if (!seenIds.has(trimmedId)) {
          seenIds.add(trimmedId);
          expectedTexts.push(trimmedText);
        }
      } else {
        expectedTexts.push(trimmedText);
      }
    }
    const state = replay(events);
    const actual = state.items.filter((i) => i.kind === 'notice');
    expect(actual.map((i) => i.text)).toEqual(expectedTexts);
    const keyed = actual.map((i) => i.id).filter((id) => seenIds.has(id));
    expect(new Set(keyed).size).toBe(keyed.length);
  }), options);
});

it('keeps idle-thread ask_user non-running and restores status cleanly on resolve', () => {
  fc.assert(fc.property(
    fc.boolean(),
    fc.boolean(),
    fc.boolean(),
    shortText,
    (hasActiveRun, isApproval, sendLateRunningStatus, reqSuffix) => {
      const thread = new ThreadStore('project', 'thread');
      const requestId = `req-${reqSuffix || '1'}`;
      if (hasActiveRun) {
        thread.applyEvent({ type: 'RUN_STARTED', runId: 'run-1' });
      }
      thread.applyEvent({
        type: 'CUSTOM',
        name: ASK_USER_EVENT_NAME,
        value: {
          request_id: requestId,
          ...(isApproval ? { approval_tool: 'shell' } : {}),
          questions: [{ header: 'Confirm', question: 'Proceed?', options: [{ label: 'Yes' }] }],
        },
      });
      expect(thread.pendingAskUser?.request_id).toBe(requestId);
      expect(thread.status).toBe(isApproval ? 'needs_approval' : 'needs_answer');
      expect(thread.isRunning).toBe(hasActiveRun);

      if (sendLateRunningStatus) {
        thread.applyEvent({
          type: 'CUSTOM',
          name: THREAD_STATUS_EVENT_NAME,
          value: { status: 'running' },
        });
        // Late 'running' status must not clobber a pending ask_user prompt.
        expect(thread.pendingAskUser?.request_id).toBe(requestId);
        expect(thread.status).toBe(isApproval ? 'needs_approval' : 'needs_answer');
      }

      thread.applyEvent({
        type: 'CUSTOM',
        name: ASK_USER_RESOLVED_EVENT_NAME,
        value: { request_id: requestId },
      });
      expect(thread.pendingAskUser).toBeNull();
      expect(thread.status).toBe(hasActiveRun ? 'running' : 'idle');
      expect(thread.isRunning).toBe(hasActiveRun);
      if (!hasActiveRun) {
        expect(thread.runStartedAtMs).toBeNull();
      }
    },
  ), options);
});

const mkSurfaceRecord = (
  instanceId: string,
  surfaceId: string,
  placement: 'inline' | 'canvas' | 'removed',
  contentRev: number,
): SurfaceRecord => ({
  instanceId,
  surfaceId,
  ownerKind: 'model',
  placement,
  contentRev,
  size: 'normal',
  payload: {
    kind: 'a2ui',
    catalogId: BASIC_CATALOG_ID,
    title: `${surfaceId} v${contentRev}`,
    components: [{ id: 'root', component: 'Text', text: `${surfaceId} v${contentRev}` }],
    dataModel: {},
  },
  stale: false,
  createdAt: '2026-01-01T00:00:00Z',
  updatedAt: '2026-01-01T00:00:00Z',
});

it('applyCanvasCommit is idempotent on duplicate/stale canvasRev and flags gaps', () => {
  fc.assert(
    fc.property(
      fc.array(fc.integer({ min: 1, max: 12 }), { minLength: 1, maxLength: 25 }),
      (revs) => {
        const slice = createEmptyCanvasSlice();
        let maxRev = 0;
        let gap = false;
        for (const rev of revs) {
          const rec = mkSurfaceRecord('sf_1', 'board', 'canvas', rev);
          const commit: CanvasCommitValue = {
            version: 1,
            threadId: 't-1',
            canvasRev: rev,
            op: rev === 1 ? 'render' : 'update',
            actor: 'model',
            revealHint: 'none',
            surface: rec,
            layout: { order: ['sf_1'], layoutRev: 1, userArranged: false },
          };
          const prev = structuredClone(slice);
          const status = applyCanvasCommit(slice, commit);
          if (rev <= maxRev) {
            expect(status).toBe('duplicate');
            expect(slice).toEqual(prev);
          } else {
            gap ||= rev > maxRev + 1;
            expect(status).toBe(gap ? 'gap' : 'applied');
            maxRev = rev;
            expect(slice.canvasRev).toBe(rev);
            expect(slice.surfacesById['sf_1']?.contentRev).toBe(rev);
          }
        }
      },
    ),
    options,
  );
});

it('setJsonPointer never mutates input, blocks prototype pollution, and caps array indices', () => {
  const segArb = fc.oneof(
    fc.constantFrom('__proto__', 'constructor', 'prototype', 'items', 'a', 'b', '0', '1', String(MAX_ARRAY_INDEX + 5)),
    shortText.filter((s) => s.length > 0 && !s.includes('/')),
  );
  const pointerArb = fc.oneof(
    fc.constant(`/items/${MAX_ARRAY_INDEX + 5}`),
    fc.array(segArb, { minLength: 1, maxLength: 4 }).map((segs) => `/${segs.join('/')}`),
  );
  const beforePrototypes = [
    prototypeDescriptors(Object.prototype),
    prototypeDescriptors(Array.prototype),
  ];
  fc.assert(
    fc.property(
      fc.record({
        items: fc.constant(['x', 'y']),
        a: fc.oneof(shortText, fc.integer()),
      }),
      pointerArb,
      fc.oneof(shortText, fc.integer(), fc.constant(null)),
      fc.boolean(),
      (doc, ptr, val, delOnNull) => {
        const before = JSON.stringify(doc);
        const after = setJsonPointer(doc, ptr, val, '', delOnNull);
        expect(JSON.stringify(doc)).toBe(before);
        expect([
          prototypeDescriptors(Object.prototype),
          prototypeDescriptors(Array.prototype),
        ]).toEqual(beforePrototypes);
        expect(typeof after).toBe('object');
        if (Array.isArray(after.items)) {
          expect(after.items.length).toBeLessThanOrEqual(MAX_ARRAY_INDEX + 1);
        }
      },
    ),
    options,
  );
});

it('MESSAGES_SNAPSHOT preserves Canvas and inline surfaces slice', () => {
  fc.assert(
    fc.property(fc.integer({ min: 1, max: 5 }), shortText, (tileCount, msgText) => {
      const thread = new ThreadStore('project', 'thread');
      const surfaces: SurfaceRecord[] = [];
      const order: string[] = [];
      for (let i = 0; i < tileCount; i++) {
        const iid = `sf_${i}`;
        surfaces.push(mkSurfaceRecord(iid, `tile-${i}`, 'canvas', 1));
        order.push(iid);
      }
      thread.applySurfacesProjection({
        schemaVersion: 1,
        threadId: 'thread',
        canvasRev: tileCount,
        layout: { order, layoutRev: tileCount, userArranged: false },
        surfaces,
      });

      thread.applyEvent({
        type: 'MESSAGES_SNAPSHOT',
        messages: [{ id: 'u1', role: 'user', content: msgText || 'hi' }],
      });

      expect(thread.canvasRev).toBe(tileCount);
      expect(thread.canvasTiles.map((t) => t.instanceId)).toEqual(order);
    }),
    options,
  );
});

it('applyA2UIOperations preserves lifecycle invariants across create, update, delete, and re-create', () => {
  const stepArb = fc.oneof(
    fc.record({ kind: fc.constant('create' as const), text: shortText }),
    fc.record({ kind: fc.constant('updateData' as const), key: fc.constantFrom('a', 'b'), val: fc.oneof(shortText, fc.constant(null)) }),
    fc.record({ kind: fc.constant('updateComp' as const), text: shortText }),
    fc.record({ kind: fc.constant('delete' as const) }),
  );
  fc.assert(
    fc.property(fc.array(stepArb, { minLength: 1, maxLength: 12 }), (steps) => {
      let surf = null;
      let expectedDeleted = false;
      for (const s of steps) {
        const prevSnapshot = surf ? JSON.stringify({ c: surf.components, d: surf.dataModel }) : null;
        if (s.kind === 'create') {
          surf = applyA2UIOperations(surf, 's1', [{
            version: '1.0',
            createSurface: {
              surfaceId: 's1',
              catalogId: BASIC_CATALOG_ID,
              components: [{ id: 'root', component: 'Text', text: s.text }],
              dataModel: { a: s.text },
            },
          }]);
          expectedDeleted = false;
          expect(surf.components.root?.text).toBe(s.text);
        } else if (s.kind === 'updateData') {
          surf = applyA2UIOperations(surf, 's1', [{
            version: '1.0',
            updateDataModel: { surfaceId: 's1', path: `/${s.key}`, value: s.val },
          }]);
          if (expectedDeleted) {
            expect(JSON.stringify({ c: surf.components, d: surf.dataModel })).toBe(prevSnapshot);
          }
        } else if (s.kind === 'updateComp') {
          surf = applyA2UIOperations(surf, 's1', [{
            version: '1.0',
            updateComponents: {
              surfaceId: 's1',
              components: [{ id: 'root', component: 'Text', text: s.text }],
            },
          }]);
          if (expectedDeleted) {
            expect(JSON.stringify({ c: surf.components, d: surf.dataModel })).toBe(prevSnapshot);
          }
        } else {
          surf = applyA2UIOperations(surf, 's1', [{
            version: '1.0',
            deleteSurface: { surfaceId: 's1' },
          }]);
          expectedDeleted = true;
          expect(surf.components).toEqual({});
          expect(surf.dataModel).toEqual({});
        }
        expect(surf.deleted).toBe(expectedDeleted);
      }
    }),
    options,
  );
});

it('ThreadStore hydration with snap.surfaces + replayed canvas commits never double-applies', async () => {
  await fc.assert(
    fc.asyncProperty(fc.integer({ min: 1, max: 6 }), async (snapRev) => {
      const thread = new ThreadStore('project', 'thread');
      const baseRec = mkSurfaceRecord('sf_1', 'status', 'canvas', snapRev);
      const nextRec = mkSurfaceRecord('sf_1', 'status', 'canvas', snapRev + 1);
      const dupCommit: AGUIEvent = {
        type: 'CUSTOM',
        name: CANVAS_COMMIT_EVENT_NAME,
        seq: 5,
        value: {
          version: 1,
          threadId: 'thread',
          canvasRev: snapRev,
          op: 'update',
          actor: 'model',
          revealHint: 'none',
          surface: baseRec,
          layout: { order: ['sf_1'], layoutRev: 1, userArranged: false },
        },
      };
      const freshCommit: AGUIEvent = {
        type: 'CUSTOM',
        name: CANVAS_COMMIT_EVENT_NAME,
        seq: 6,
        value: {
          version: 1,
          threadId: 'thread',
          canvasRev: snapRev + 1,
          op: 'update',
          actor: 'model',
          revealHint: 'none',
          surface: nextRec,
          layout: { order: ['sf_1'], layoutRev: 1, userArranged: false },
        },
      };

      const pending = thread.hydrate(
        Promise.resolve({
          threadId: 'thread',
          lastSeq: 5,
          status: 'idle',
          summary: null,
          snapshot,
          surfaces: {
            schemaVersion: 1,
            threadId: 'thread',
            canvasRev: snapRev,
            layout: { order: ['sf_1'], layoutRev: 1, userArranged: false },
            surfaces: [baseRec],
          },
          liveEvents: [dupCommit],
          pendingAskUser: null,
          pendingInterrupts: [],
          queue: [],
        }),
      );
      // Buffer both a duplicate and a post-snapshot commit during hydration
      thread.applyEvent(dupCommit);
      thread.applyEvent(freshCommit);
      await pending;

      expect(thread.canvasRev).toBe(snapRev + 1);
      expect(thread.surfacesById['sf_1']?.contentRev).toBe(snapRev + 1);
      expect(thread.canvasTiles).toHaveLength(1);
    }),
    options,
  );
});

it('detects 0 -> N>1 canvasRev gaps and parses surface-action prompts cleanly', () => {
  const slice = createEmptyCanvasSlice();
  const status = applyCanvasCommit(slice, {
    version: 1,
    threadId: 'thread',
    canvasRev: 3,
    op: 'update',
    actor: 'model',
    revealHint: 'none',
    surface: mkSurfaceRecord('sf_1', 'dash', 'canvas', 3),
    layout: { order: ['sf_1'], layoutRev: 1, userArranged: false },
  });
  expect(status).toBe('gap');

  const tagged =
    '[[ara:surface-action {"title":"Plan","label":"Approve","actionId":"approve","surfaceId":"plan","instanceId":"sf_1","mode":"turn"}]]\nUser clicked surface action';
  const parsed = parseSurfaceActionPrompt(tagged);
  expect(parsed).toEqual({
    title: 'Plan',
    label: 'Approve',
    actionId: 'approve',
    surfaceId: 'plan',
    instanceId: 'sf_1',
    mode: 'turn',
  });

  const thread = new ThreadStore('project', 'thread');
  thread.appendUserPrompt(tagged, 'u-act-1');
  expect(thread.items).toHaveLength(1);
  expect(thread.items[0]?.kind).toBe('surface-action');

  // Rehydrating via MESSAGES_SNAPSHOT also renders a surface-action chip, not a raw user bubble.
  thread.applyEvent({
    type: 'MESSAGES_SNAPSHOT',
    messages: [{ id: 'u-act-1', role: 'user', content: tagged }],
  });
  expect(thread.items).toHaveLength(1);
  expect(thread.items[0]?.kind).toBe('surface-action');
});

const canvasCommit = (rev: number, surface?: SurfaceRecord, op: CanvasCommitValue['op'] = 'update'): CanvasCommitValue => ({
  version: 1, canvasRev: rev, threadId: 'thread', actor: 'model', op, revealHint: 'none', surface,
  layout: { order: ['sf_1'], layoutRev: 1, userArranged: false },
});

const projection = (rev: number, surfaces: SurfaceRecord[] = []) => ({
  schemaVersion: 1 as const, threadId: 'thread', canvasRev: rev, surfaces,
  layout: { order: surfaces.map((record) => record.instanceId), layoutRev: 1, userArranged: false },
});

it('keeps a revision gap pending through failed and stale resyncs', () => {
  fc.assert(fc.property(fc.integer({ min: 2, max: 40 }), (gap) => {
    const slice = createEmptyCanvasSlice();
    applyCanvasCommit(slice, canvasCommit(1));
    expect(applyCanvasCommit(slice, canvasCommit(1 + gap))).toBe('gap');
    // No hydration occurs when a request fails.
    expect(applyCanvasCommit(slice, canvasCommit(2 + gap))).toBe('gap');
    hydrateCanvasProjection(slice, projection(1 + gap));
    expect(slice.canvasNeedsResync).toBe(true);
    expect(slice.canvasRev).toBe(2 + gap);
    expect(applyCanvasCommit(slice, canvasCommit(3 + gap))).toBe('gap');
    hydrateCanvasProjection(slice, projection(3 + gap));
    expect(slice.canvasNeedsResync).toBe(false);
    expect(applyCanvasCommit(slice, canvasCommit(4 + gap))).toBe('applied');
  }), options);
});

it('preserves draft paths across interaction and independent updates', () => {
  fc.assert(fc.property(shortText, shortText, (draft, other) => {
    const slice = createEmptyCanvasSlice();
    const record = mkSurfaceRecord('sf_1', 'tile', 'canvas', 1);
    if (record.payload.kind !== 'a2ui') throw new Error('Expected A2UI');
    record.payload.dataModel = { nested: { field: 'server', other: null } };
    applyCanvasCommit(slice, canvasCommit(1, record));
    updateCanvasDraft(slice, 'sf_1', { nested: { field: draft, other: null } });

    const model = () => {
      const payload = slice.surfacesById.sf_1.payload;
      return payload.kind === 'a2ui' ? payload.dataModel : null;
    };
    applyCanvasCommit(slice, canvasCommit(2, record, 'interaction'));
    expect(model()).toEqual({ nested: { field: draft, other: null } });

    record.contentRev = 2;
    record.payload.dataModel = { nested: { field: 'server', other } };
    applyCanvasCommit(slice, canvasCommit(3, record));
    expect(model()).toEqual({ nested: { field: draft, other } });

    record.contentRev = 3;
    record.payload.dataModel = { nested: { field: 'new server', other } };
    applyCanvasCommit(slice, canvasCommit(4, record));
    expect(model()).toEqual({ nested: { field: 'new server', other } });

    record.placement = 'removed';
    applyCanvasCommit(slice, canvasCommit(5, record, 'remove'));
    expect(slice.canvasDraftBaselines).toEqual({});
  }), options);
});

it('parses action metadata containing command prefixes, line breaks, and closing delimiters', () => {
  fc.assert(fc.property(fc.constantFrom('/', '!'), shortText, shortText, (prefix, title, text) => {
    const meta = { surfaceId: 'plan', actionId: 'go', label: prefix + text + '\n]]', title: title + ']]\n' };
    const encoded = JSON.stringify(meta).replaceAll(SURFACE_ACTION_SUFFIX, '\\u005d\\u005d');
    expect(parseSurfaceActionPrompt(SURFACE_ACTION_PREFIX + encoded + ']]\nUntrusted UI metadata'))
      .toMatchObject(meta);
    expect(parseSurfaceActionPrompt(SURFACE_ACTION_PREFIX + encoded + '\n]]')).toBeNull();
  }), options);
});

it('resets revision, layout, records, pending gap and drafts on a thread reset', () => {
  fc.assert(fc.property(fc.integer({ min: 2, max: 40 }), shortText, (rev, value) => {
    const slice = createEmptyCanvasSlice();
    applyCanvasCommit(slice, canvasCommit(rev, mkSurfaceRecord('sf_1', 'tile', 'canvas', 1)));
    updateCanvasDraft(slice, 'sf_1', { field: value });
    expect(Object.keys(slice.canvasDraftBaselines)).toEqual(['sf_1']);
    hydrateCanvasProjection(slice, null);
    expect(slice).toEqual(createEmptyCanvasSlice());
    expect(applyCanvasCommit(slice, canvasCommit(1))).toBe('applied');
  }), options);
});

it('re-hydrates cleanly on reconnect without duplicating or losing messages or unsent draft', async () => {
  await fc.assert(
    fc.asyncProperty(
      fc.integer({ min: 1, max: 5 }),
      fc.integer({ min: 0, max: 5 }),
      fc.integer({ min: 0, max: 5 }),
      shortText,
      async (beforeCount, missedInSnap, afterSnap, draft) => {
        const thread = new ThreadStore('project', 'thread');
        thread.composerDraft = draft;

        // 1. Live session before disconnect receives seq 1..beforeCount.
        for (let seq = 1; seq <= beforeCount; seq++) {
          thread.applyEvent(notice(seq, `ev-${seq}`), { isActive: true });
        }
        thread.hydrated = true;

        // 2. Disconnect, then reconnect: snapshot covers 1..(beforeCount + missedInSnap),
        //    and SSE replays overlapping missedInSnap + fresh afterSnap events.
        const snapWatermark = beforeCount + missedInSnap;
        const liveEvents: AGUIEvent[] = [];
        for (let seq = 1; seq <= snapWatermark; seq++) {
          liveEvents.push(notice(seq, `ev-${seq}`));
        }
        await thread.hydrate(
          Promise.resolve({
            threadId: 'thread',
            lastSeq: snapWatermark,
            status: 'idle',
            summary: null,
            snapshot: { type: 'MESSAGES_SNAPSHOT', messages: [] },
            liveEvents,
            pendingAskUser: null,
            pendingInterrupts: [],
            queue: [],
          }),
        );
        for (let seq = beforeCount + 1; seq <= snapWatermark + afterSnap; seq++) {
          thread.applyEvent(notice(seq, `ev-${seq}`), { isActive: true });
        }

        const expected = Array.from({ length: snapWatermark + afterSnap }, (_, i) => `ev-${i + 1}`);
        expect(notices(thread)).toEqual(expected);
        expect(thread.composerDraft).toBe(draft);
      },
    ),
    options,
  );
});

it('sums per-model usage once and keeps reasoning within output tokens', () => {
  const count = fc.integer({ min: 0, max: 1_000_000 });
  const model = fc.record({ inputTokens: count, text: count, reasoningTokens: count });
  fc.assert(fc.property(fc.array(model, { minLength: 1, maxLength: 12 }), (models) => {
    const state = createReducerState();
    const usage = models.map(({ inputTokens, text, reasoningTokens }) => ({
      inputTokens, outputTokens: text + reasoningTokens, reasoningTokens,
    }));
    applyAguiEvent(state, { type: 'RUN_FINISHED', usage });
    expect(state.usage.reasoningTokens).toBe(models.reduce((n, m) => n + m.reasoningTokens, 0));
    expect(state.usage.totalTokens).toBe(models.reduce((n, m) => n + m.inputTokens + m.text + m.reasoningTokens, 0));
    const legacy = createReducerState();
    for (const entry of usage) accumulateUsage(legacy, entry);
    expect(state.usage).toEqual(legacy.usage);
  }), options);
});
