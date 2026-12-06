import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  DraftSyncQueue,
  applyDataModelDiff,
  diffDataModelPaths,
  parseWebLayoutOverrides,
  type DraftMutation,
  type DraftTarget,
} from './canvasCoDrive';

const target = (instanceId = 'tile-1', threadId = 't1'): DraftTarget => ({
  threadKey: `p1:${threadId}`, projectId: 'p1', threadId, instanceId,
});

describe('diffDataModelPaths', () => {
  it('returns only changed RFC 6901 leaf paths and ignores unchanged siblings', () => {
    const prev = {
      form: { note_id: 'n1', title: 'Old', body: 'Same' },
      stats: { count: 4 },
    };
    const next = {
      form: { note_id: 'n1', title: 'New', body: 'Same' },
      stats: { count: 4 },
    };
    expect(diffDataModelPaths(prev, next)).toEqual({ patch: { '/form/title': 'New' }, deletes: [] });
  });

  it('escapes tilde and slash segments and skips prototype keys', () => {
    const diff = diffDataModelPaths(
      {},
      { 'a/b': { 'c~d': 1 }, constructor: 'bad' },
    );
    expect(diff).toEqual({ patch: { '/a~1b': { 'c~d': 1 } }, deletes: [] });
  });

  it('emits explicit deletes for removed and cleared keys while keeping JSON null in patch', () => {
    const prev = { form: { title: 'x', tags: { a: 1, b: 2 } }, gone: true, keep: 1 };
    const next = { form: { title: null, tags: {} }, keep: 1 };
    const diff = diffDataModelPaths(prev, next);
    expect(diff.patch).toEqual({ '/form/title': null });
    expect(diff.deletes.sort()).toEqual(['/form/tags/a', '/form/tags/b', '/gone']);
    expect(applyDataModelDiff(prev, diff)).toEqual(next);
  });
});

describe('DraftSyncQueue', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('debounces and merges rapid edits to the same tile and flushes on demand', async () => {
    vi.useFakeTimers();
    const sent: Array<{ iid: string; patch: Record<string, unknown> }> = [];
    const queue = new DraftSyncQueue(async (t, mutation) => {
      sent.push({ iid: t.instanceId, patch: mutation.patch });
    }, { delayMs: 300 });

    queue.enqueue(target(), { patch: { '/form/title': 'H' }, deletes: [] });
    queue.enqueue(target(), { patch: { '/form/title': 'Hi', '/form/body': 'B' }, deletes: [] });
    expect(sent).toHaveLength(0);

    await queue.flush('p1:t1', 'tile-1');
    expect(sent).toEqual([
      { iid: 'tile-1', patch: { '/form/title': 'Hi', '/form/body': 'B' } },
    ]);

    // Advancing timers afterwards should not double-send.
    await vi.advanceTimersByTimeAsync(500);
    expect(sent).toHaveLength(1);
  });

  it('sends automatically after the debounce window with a unique clientMutationId and deletes', async () => {
    vi.useFakeTimers();
    const sent: DraftMutation[] = [];
    const queue = new DraftSyncQueue(async (_t, mutation) => {
      sent.push(mutation);
    }, { delayMs: 250 });

    queue.enqueue(target(), { patch: { '/form/x': 42 }, deletes: ['/form/y'] });
    await vi.advanceTimersByTimeAsync(300);
    queue.enqueue(target(), { patch: { '/form/x': 43 }, deletes: [] });
    await vi.advanceTimersByTimeAsync(300);
    expect(sent.map((m) => [m.patch, m.deletes])).toEqual([
      [{ '/form/x': 42 }, ['/form/y']],
      [{ '/form/x': 43 }, []],
    ]);
    expect(sent[0].clientMutationId).toBeTruthy();
    expect(sent[0].clientMutationId).not.toBe(sent[1].clientMutationId);
  });

  it('surfaces failed sends through onError instead of silently dropping them', async () => {
    const errors: Array<[string, unknown]> = [];
    const acks: string[] = [];
    const queue = new DraftSyncQueue(async () => {
      throw new Error('offline');
    }, {
      delayMs: 10,
      onAck: (_t, m) => acks.push(m.clientMutationId),
      onError: (_t, m, err) => errors.push([m.clientMutationId, err]),
    });
    queue.enqueue(target(), { patch: { '/a': 1 }, deletes: [] });
    await queue.flush('p1:t1', 'tile-1');
    expect(acks).toEqual([]);
    expect(errors).toHaveLength(1);
    expect((errors[0][1] as Error).message).toBe('offline');
  });

  it('drops queued edits on clear() without sending', async () => {
    vi.useFakeTimers();
    const send = vi.fn(async () => {});
    const queue = new DraftSyncQueue(send, { delayMs: 50 });
    queue.enqueue(target(), { patch: { '/a': 1 }, deletes: [] });
    queue.clear();
    await vi.advanceTimersByTimeAsync(200);
    await queue.flushAll();
    expect(send).not.toHaveBeenCalled();
  });
});

describe('parseWebLayoutOverrides', () => {
  it('returns nulls cleanly when no query overrides are present', () => {
    expect(parseWebLayoutOverrides()).toEqual({ layout: null, canvas: null });
  });
});
