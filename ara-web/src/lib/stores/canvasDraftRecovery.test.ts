import fc from 'fast-check';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { CanvasCommitValue, SurfaceRecord } from '../types';
import { DraftSyncQueue, applyDataModelDiff, diffDataModelPaths, type DraftMutation } from './canvasCoDrive';
import {
  applyCanvasCommit, markCanvasDraftSent, rebaseCanvasDraft, rollbackCanvasDraftMutation, updateCanvasDraft,
} from './canvasReducer';
import { ThreadStore } from './thread.svelte';

type JsonRecord = Record<string, unknown>;

afterEach(() => {
  vi.useRealTimers();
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
const modelOf = (thread: ThreadStore) => {
  const payload = thread.surfacesById.sf.payload;
  return payload.kind === 'a2ui' ? payload.dataModel : undefined;
};

/** Deep `Proxy` wrapping, exactly what Svelte 5 `$state` hands out in the browser (uncloneable). */
function stateProxy<T>(value: T): T {
  if (value === null || typeof value !== 'object') return value;
  const target = Array.isArray(value) ? value.map(stateProxy) : Object.fromEntries(
    Object.entries(value).map(([k, v]) => [k, stateProxy(v)]),
  );
  return new Proxy(target, {}) as T;
}

describe('Svelte $state proxies', () => {
  it('applies another client commit during a dirty multiselect edit without DataCloneError', () => {
    const thread = new ThreadStore('p', 't');
    applyCanvasCommit(thread, commit(1, tile({ choices: ['a'], note: '' }, 1), 'model'));
    // The multiselect writes its reactive `/choices` array straight from component state.
    updateCanvasDraft(thread, 'sf', stateProxy({ choices: ['a', 'b'], note: '' }));
    const local = modelOf(thread);
    expect(() => structuredClone(local)).toThrow(/clone/i); // the proxy really is uncloneable

    expect(() => applyCanvasCommit(thread, commit(2, tile({ choices: ['a'], note: 'peer' }, 2), 'user'))).not.toThrow();
    expect(modelOf(thread)).toEqual({ choices: ['a', 'b'], note: 'peer' });
    expect(() => applyCanvasCommit(thread, commit(3, tile({ choices: ['a'], note: 'agent' }, 3), 'model'))).not.toThrow();
    expect(() => rebaseCanvasDraft(thread, 'sf', { choices: [], note: 'handler' })).not.toThrow();
    expect(modelOf(thread)).toEqual({ choices: ['a', 'b'], note: 'handler' });
    expect(() => diffDataModelPaths(modelOf(thread), { choices: ['b'], note: 'x' })).not.toThrow();
    expect(applyDataModelDiff(modelOf(thread), { patch: { '/choices': modelOf(thread)?.choices }, deletes: [] }))
      .toEqual({ choices: ['a', 'b'], note: 'handler' });
  });
});

describe('equal-length array diffing', () => {
  it('diffs equal-length arrays element-by-element and replaces arrays whose length changed', () => {
    const prev = { items: [{ name: 'a', qty: 1 }, { name: 'b', qty: 2 }], tags: ['x'] };
    expect(diffDataModelPaths(prev, { items: [{ name: 'A', qty: 1 }, { name: 'b', qty: 2 }], tags: ['x'] }))
      .toEqual({ patch: { '/items/0/name': 'A' }, deletes: [] });
    expect(diffDataModelPaths(prev, { ...prev, tags: ['x', 'y'] })).toEqual({ patch: { '/tags': ['x', 'y'] }, deletes: [] });
    expect(diffDataModelPaths(prev, { ...prev, tags: ['y'] })).toEqual({ patch: { '/tags/0': 'y' }, deletes: [] });
  });

  it('falls back to a whole-array write when an edit touches many elements (bounded patch size)', () => {
    const prev = { rows: Array.from({ length: 40 }, (_, i) => i) };
    const next = { rows: [...prev.rows].reverse() };
    expect(diffDataModelPaths(prev, next)).toEqual({ patch: { '/rows': next.rows }, deletes: [] });
  });

  it('round-trips arbitrary models containing arrays of records', () => {
    const row = fc.dictionary(fc.constantFrom('name', 'qty', 'ok'), fc.oneof(fc.integer(), fc.string({ maxLength: 2 })), {
      maxKeys: 3, noNullPrototype: true,
    });
    const model = fc.record({ items: fc.array(row, { maxLength: 4 }), title: fc.string({ maxLength: 3 }) });
    fc.assert(fc.property(model, model, (prev, next) => {
      expect(applyDataModelDiff(prev, diffDataModelPaths(prev, next))).toEqual(next);
    }), { numRuns: 200, seed: 11 });
  });

  it("editing one row's field never overwrites another client's concurrent edit to a sibling field", () => {
    const thread = new ThreadStore('p', 't');
    const rows = [{ name: 'a', qty: 1 }, { name: 'b', qty: 2 }];
    applyCanvasCommit(thread, commit(1, tile({ items: rows }, 1), 'model'));
    const diff = updateCanvasDraft(thread, 'sf', { items: [{ name: 'mine', qty: 1 }, { name: 'b', qty: 2 }] });
    expect(diff.patch).toEqual({ '/items/0/name': 'mine' });
    markCanvasDraftSent(thread, 'sf', 'm1', ['/items/0/name']);
    // Peer edits row 0's qty and row 1's name concurrently.
    applyCanvasCommit(thread, commit(2, tile({ items: [{ name: 'a', qty: 9 }, { name: 'peer', qty: 2 }] }, 2), 'user'));
    expect(modelOf(thread)).toEqual({ items: [{ name: 'mine', qty: 9 }, { name: 'peer', qty: 2 }] });
    // The server applying our pointer on its state yields the same converged model.
    expect(applyDataModelDiff({ items: [{ name: 'a', qty: 9 }, { name: 'peer', qty: 2 }] }, diff)).toEqual(modelOf(thread));
  });
});

describe('permanent rejection rollback', () => {
  it('reverts rejected pointers to server values and stops masking later server updates', () => {
    const thread = new ThreadStore('p', 't');
    applyCanvasCommit(thread, commit(1, tile({ title: 'server', note: 'n' }, 1), 'model'));
    updateCanvasDraft(thread, 'sf', { title: 'rejected', note: 'n' });
    markCanvasDraftSent(thread, 'sf', 'm1', ['/title']);
    rollbackCanvasDraftMutation(thread, 'sf', 'm1');
    expect(modelOf(thread)).toEqual({ title: 'server', note: 'n' });
    expect(thread.canvasDraftDirty).toEqual({});
    applyCanvasCommit(thread, commit(2, tile({ title: 'agent', note: 'n' }, 2), 'model'));
    expect(modelOf(thread)).toEqual({ title: 'agent', note: 'n' });
  });

  it('keeps other still-dirty pointers when only one batch is rejected', () => {
    const thread = new ThreadStore('p', 't');
    applyCanvasCommit(thread, commit(1, tile({ a: 1, b: 1 }, 1), 'model'));
    updateCanvasDraft(thread, 'sf', { a: 2, b: 1 });
    markCanvasDraftSent(thread, 'sf', 'm1', ['/a']);
    updateCanvasDraft(thread, 'sf', { a: 2, b: 2 });
    rollbackCanvasDraftMutation(thread, 'sf', 'm1');
    expect(modelOf(thread)).toEqual({ a: 1, b: 2 });
    expect(thread.canvasDraftDirty.sf).toEqual({ '/b': null });
  });
});

const target = { threadKey: 'p:t', projectId: 'p', threadId: 't', instanceId: 'sf' };

describe('DraftSyncQueue failure handling', () => {
  it('re-queues retryable failures beneath newer edits with backoff, then succeeds', async () => {
    vi.useFakeTimers();
    const sent: DraftMutation[] = [];
    let fail = 2;
    const requeued: boolean[] = [];
    const acks: string[] = [];
    const queue = new DraftSyncQueue(async (_t, m) => {
      sent.push(m);
      if (fail-- > 0) throw new TypeError('network down');
    }, {
      delayMs: 10, retryBaseDelayMs: 100, maxRetries: 3, classifyError: () => 'retry',
      onRequeue: (_t, _m, _e, { willRetry }) => requeued.push(willRetry),
      onAck: (_t, m) => acks.push(m.clientMutationId),
    });
    queue.enqueue(target, { patch: { '/a': 1, '/b': 1 }, deletes: [] });
    await vi.advanceTimersByTimeAsync(10);
    queue.enqueue(target, { patch: { '/b': 2 }, deletes: [] }); // newer edit wins over the failed batch
    await vi.advanceTimersByTimeAsync(10);
    await vi.advanceTimersByTimeAsync(200);
    expect(requeued).toEqual([true, true]);
    expect(sent.at(-1)).toMatchObject({ patch: { '/a': 1, '/b': 2 }, deletes: [] });
    expect(acks).toEqual([sent.at(-1)?.clientMutationId]);
  });

  it('holds ops after bounded retries and resends them with the next edit', async () => {
    vi.useFakeTimers();
    const send = vi.fn(async (_t: unknown, _m: DraftMutation): Promise<void> => { throw new TypeError('offline'); });
    const requeued: boolean[] = [];
    const queue = new DraftSyncQueue(send, {
      delayMs: 10, retryBaseDelayMs: 10, maxRetries: 2, classifyError: () => 'retry',
      onRequeue: (_t, _m, _e, { willRetry }) => requeued.push(willRetry),
    });
    queue.enqueue(target, { patch: { '/a': 1 }, deletes: [] });
    await vi.advanceTimersByTimeAsync(10_000);
    expect(send).toHaveBeenCalledTimes(3);
    expect(requeued).toEqual([true, true, false]);
    send.mockImplementation(async () => {});
    queue.enqueue(target, { patch: { '/c': 3 }, deletes: [] });
    await vi.advanceTimersByTimeAsync(10);
    expect(send).toHaveBeenLastCalledWith(target, expect.objectContaining({ patch: { '/a': 1, '/c': 3 } }));
  });

  it('drops permanent failures through onError without re-queueing', async () => {
    const errors: string[] = [];
    const send = vi.fn(async () => { throw new Error('400'); });
    const queue = new DraftSyncQueue(send, {
      delayMs: 1e9, classifyError: () => 'drop', onError: (_t, m) => errors.push(m.clientMutationId),
    });
    queue.enqueue(target, { patch: { '/a': 1 }, deletes: [] });
    await queue.flush('p:t', 'sf');
    await queue.flush('p:t', 'sf');
    expect(send).toHaveBeenCalledTimes(1);
    expect(errors).toHaveLength(1);
  });
});
