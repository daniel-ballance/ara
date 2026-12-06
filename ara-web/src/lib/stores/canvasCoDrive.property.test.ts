import fc from 'fast-check';
import { describe, expect, it } from 'vitest';
import {
  DraftSyncQueue,
  applyDataModelDiff,
  diffDataModelPaths,
  type DataModelDiff,
  type DraftMutation,
  type DraftTarget,
} from './canvasCoDrive';
import {
  acknowledgeCanvasDraftMutation,
  applyCanvasCommit,
  createEmptyCanvasSlice,
  markCanvasDraftSent,
  updateCanvasDraft,
} from './canvasReducer';
import type { CanvasCommitValue, SurfaceRecord } from '../types';

type JsonRecord = Record<string, unknown>;

const options = { numRuns: 150, seed: 7 };
const UNSAFE = new Set(['__proto__', 'constructor', 'prototype']);
const key = fc
  .oneof(fc.constantFrom('a', 'b', 'c', 'a/b', 'm~n', '~1', '', 'k'), fc.string({ maxLength: 3 }))
  .filter((k) => !UNSAFE.has(k));
const { model } = fc.letrec<{ model: JsonRecord; value: unknown }>((tie) => ({
  model: fc.dictionary(key, tie('value'), { maxKeys: 4, noNullPrototype: true }),
  value: fc.oneof(
    { depthSize: 'small' },
    fc.constant(null),
    fc.integer({ min: -3, max: 3 }),
    fc.string({ maxLength: 3 }),
    fc.boolean(),
    fc.array(fc.integer({ min: 0, max: 3 }), { maxLength: 3 }),
    tie('model'),
  ),
}));

const pathsOf = (diff: DataModelDiff) => [...Object.keys(diff.patch), ...diff.deletes];
const nests = (a: string, b: string) => a === b || a.startsWith(`${b}/`) || b.startsWith(`${a}/`);

describe('diffDataModelPaths + applyDataModelDiff', () => {
  it('applying { patch, deletes } to prev yields exactly next (deletes, nulls, escaped segments)', () => {
    fc.assert(fc.property(model, model, (prev, next) => {
      const before = structuredClone(prev);
      const diff = diffDataModelPaths(prev, next);
      expect(applyDataModelDiff(prev, diff)).toEqual(next);
      expect(prev).toEqual(before);
      // Paths never nest, so the change set is order-independent; JSON nulls are patches.
      const paths = pathsOf(diff);
      paths.forEach((p, i) => paths.slice(i + 1).forEach((q) => expect(nests(p, q)).toBe(false)));
      for (const value of Object.values(diff.patch)) expect(value).not.toBeUndefined();
      expect(Object.keys(diff.patch).filter((p) => diff.deletes.includes(p))).toEqual([]);
    }), options);
  });

  it('is empty for identical models and emits nested deletes for objects cleared to {}', () => {
    fc.assert(fc.property(model, key, model, (base, field, inner) => {
      expect(diffDataModelPaths(base, structuredClone(base))).toEqual({ patch: {}, deletes: [] });
      const prev = { ...base, [field]: inner };
      const next = { ...base, [field]: {} };
      const diff = diffDataModelPaths(prev, next);
      expect(applyDataModelDiff(prev, diff)).toEqual(next);
      if (Object.keys(inner).length > 0) {
        expect(diff.deletes.length).toBe(Object.keys(inner).length);
        expect(Object.keys(diff.patch)).toEqual([]);
      }
    }), options);
  });

  it('disjoint user edits commute', () => {
    const edits = fc.uniqueArray(fc.tuple(key, fc.option(model, { nil: undefined })), {
      selector: ([k]) => k, minLength: 2, maxLength: 6,
    });
    fc.assert(fc.property(model, edits, (base, all) => {
      const half = Math.ceil(all.length / 2);
      const editWith = (subset: typeof all) => {
        const next = structuredClone(base);
        for (const [k, v] of subset) {
          if (v === undefined) delete next[k];
          else next[k] = v;
        }
        return next;
      };
      const dA = diffDataModelPaths(base, editWith(all.slice(0, half)));
      const dB = diffDataModelPaths(base, editWith(all.slice(half)));
      const expected = editWith(all);
      expect(applyDataModelDiff(applyDataModelDiff(base, dA), dB)).toEqual(expected);
      expect(applyDataModelDiff(applyDataModelDiff(base, dB), dA)).toEqual(expected);
    }), options);
  });
});

const targetFor = (thread: string, instance: string): DraftTarget => ({
  threadKey: `p:${thread}`, projectId: 'p', threadId: thread, instanceId: instance,
});
const keyOf = (t: DraftTarget) => `${t.threadKey}|${t.instanceId}`;

describe('DraftSyncQueue', () => {
  it('folds queued diffs into one batch equivalent to applying them in order on any server state', async () => {
    await fc.assert(fc.asyncProperty(model, fc.array(fc.tuple(model, model), { minLength: 1, maxLength: 5 }),
      async (server, pairs) => {
        const sent: DraftMutation[] = [];
        const queue = new DraftSyncQueue(async (_t, m) => { sent.push(m); }, { delayMs: 1e9 });
        const diffs = pairs.map(([a, b]) => diffDataModelPaths(a, b));
        for (const diff of diffs) queue.enqueue(targetFor('t1', 'i1'), diff);
        await queue.flush('p:t1', 'i1');
        const sequential = diffs.reduce<JsonRecord>((acc, d) => applyDataModelDiff(acc, d), server);
        const merged = sent.reduce<JsonRecord>((acc, m) => applyDataModelDiff(acc, m), server);
        expect(merged).toEqual(sequential);
        expect(sent.length).toBeLessThanOrEqual(1);
      }), options);
  });

  const command = fc.oneof(
    fc.record({ kind: fc.constant('edit' as const), thread: fc.constantFrom('t1', 't2'), instance: fc.constantFrom('i1', 'i2'), next: model }),
    fc.record({ kind: fc.constant('flush' as const), thread: fc.constantFrom('t1', 't2'), instance: fc.constantFrom('i1', 'i2') }),
    fc.record({ kind: fc.constant('step' as const) }),
  );

  it('serializes sends per (threadKey, instanceId), flush awaits that key, and mid-flight edits survive', async () => {
    await fc.assert(fc.asyncProperty(fc.scheduler(), fc.array(command, { minLength: 1, maxLength: 24 }),
      async (s, commands) => {
        const inFlight = new Map<string, number>();
        const dispatched = new Map<string, number>();
        const completed = new Map<string, number>();
        const sentOrder = new Map<string, DraftMutation[]>();
        let violations = 0;
        const bump = (m: Map<string, number>, k: string, by = 1) => m.set(k, (m.get(k) ?? 0) + by);
        const queue = new DraftSyncQueue(async (t, m) => {
          const k = keyOf(t);
          bump(inFlight, k);
          if ((inFlight.get(k) ?? 0) > 1) violations += 1;
          sentOrder.set(k, [...(sentOrder.get(k) ?? []), m]);
          await s.schedule(Promise.resolve(), `send ${k}`);
          bump(inFlight, k, -1);
          bump(completed, k);
        }, { delayMs: 1e9, onSend: (t) => bump(dispatched, keyOf(t)) });

        const local = new Map<string, JsonRecord>();
        const pending: Promise<void>[] = [];
        for (const cmd of commands) {
          if (cmd.kind === 'edit') {
            const t = targetFor(cmd.thread, cmd.instance);
            queue.enqueue(t, diffDataModelPaths(local.get(keyOf(t)) ?? {}, cmd.next));
            local.set(keyOf(t), cmd.next);
          } else if (cmd.kind === 'flush') {
            const t = targetFor(cmd.thread, cmd.instance);
            const k = keyOf(t);
            const flushed = queue.flush(t.threadKey, t.instanceId);
            const mustComplete = dispatched.get(k) ?? 0;
            pending.push(flushed.then(() => {
              expect(completed.get(k) ?? 0).toBeGreaterThanOrEqual(mustComplete);
            }));
          } else if (s.count() > 0) {
            await s.waitOne();
          }
        }
        pending.push(queue.flushAll());
        await s.waitFor(Promise.all(pending));

        expect(violations).toBe(0);
        for (const [k, finalModel] of local) {
          const replayed = (sentOrder.get(k) ?? []).reduce<JsonRecord>((acc, m) => applyDataModelDiff(acc, m), {});
          expect(replayed).toEqual(finalModel);
        }
      }), { ...options, numRuns: 100 });
  });

  it('flush for one thread never waits on a forked thread sharing the same instanceId', async () => {
    const queue = new DraftSyncQueue(
      (t) => (t.threadId === 'fork' ? new Promise<void>(() => {}) : Promise.resolve()),
      { delayMs: 1e9 },
    );
    queue.enqueue(targetFor('fork', 'tile'), { patch: { '/x': 1 }, deletes: [] });
    void queue.flush('p:fork', 'tile');
    queue.enqueue(targetFor('main', 'tile'), { patch: { '/x': 2 }, deletes: [] });
    await expect(queue.flush('p:main', 'tile')).resolves.toBeUndefined();
  });
});

const tile = (dataModel: JsonRecord, contentRev: number): SurfaceRecord => ({
  instanceId: 'sf', surfaceId: 'form', ownerKind: 'model', placement: 'canvas', contentRev, size: 'normal',
  payload: { kind: 'a2ui', components: [{ id: 'root', component: 'Column', children: [] }], dataModel },
  stale: false, createdAt: '', updatedAt: '',
});
const commit = (rev: number, surface: SurfaceRecord, actor: CanvasCommitValue['actor']): CanvasCommitValue => ({
  version: 1, threadId: 't', canvasRev: rev, op: 'update', actor, revealHint: 'none', surface,
  layout: { order: ['sf'], layoutRev: 1, userArranged: false },
});
const localModel = (slice: ReturnType<typeof createEmptyCanvasSlice>) => {
  const payload = slice.surfacesById.sf.payload;
  return payload.kind === 'a2ui' ? payload.dataModel : undefined;
};

describe('draft acknowledgement', () => {
  it('user update commits keep unacknowledged local edits and only settle acknowledged ones', () => {
    fc.assert(fc.property(fc.string({ maxLength: 6 }), fc.string({ maxLength: 6 }), fc.string({ maxLength: 6 }),
      (first, newer, foreign) => {
        const slice = createEmptyCanvasSlice();
        applyCanvasCommit(slice, commit(1, tile({ title: '', note: '' }, 1), 'model'));
        const d1 = updateCanvasDraft(slice, 'sf', { title: first, note: '' });
        markCanvasDraftSent(slice, 'sf', 'm1', pathsOf(d1));
        // Newer local edit while m1 is in flight (same path) plus an unrelated foreign user edit.
        updateCanvasDraft(slice, 'sf', { title: first + newer + '!', note: '' });
        applyCanvasCommit(slice, commit(2, tile({ title: first, note: foreign }, 2), 'user'));
        expect(localModel(slice)).toEqual({ title: first + newer + '!', note: foreign });
        acknowledgeCanvasDraftMutation(slice, 'sf', 'm1');
        expect(slice.canvasDraftDirty.sf).toEqual({ '/title': null });
      }), options);
  });

  it('adopts the server model once every local edit is acknowledged', () => {
    const slice = createEmptyCanvasSlice();
    applyCanvasCommit(slice, commit(1, tile({ title: 'a' }, 1), 'model'));
    const diff = updateCanvasDraft(slice, 'sf', { title: 'b' });
    markCanvasDraftSent(slice, 'sf', 'm1', pathsOf(diff));
    acknowledgeCanvasDraftMutation(slice, 'sf', 'm1');
    applyCanvasCommit(slice, commit(2, tile({ title: 'server' }, 2), 'user'));
    expect(localModel(slice)).toEqual({ title: 'server' });
    expect(slice.canvasDraftDirty).toEqual({});
    expect(slice.canvasDraftBaselines).toEqual({});
  });
});
