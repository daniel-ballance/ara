import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  DraftSyncQueue,
  diffDataModelPaths,
  parseWebLayoutOverrides,
} from './canvasCoDrive';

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
    expect(diffDataModelPaths(prev, next)).toEqual({ '/form/title': 'New' });
  });

  it('escapes tilde and slash segments and skips prototype keys', () => {
    const patch = diffDataModelPaths(
      {},
      { 'a/b': { 'c~d': 1 }, constructor: 'bad' },
    );
    expect(patch).toEqual({ '/a~1b': { 'c~d': 1 } });
  });
});

describe('DraftSyncQueue', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('debounces and merges rapid edits to the same tile and flushes on demand', async () => {
    vi.useFakeTimers();
    const sent: Array<{ iid: string; patch: Record<string, unknown> }> = [];
    const queue = new DraftSyncQueue(async (_pid, _tid, iid, patch) => {
      sent.push({ iid, patch });
    }, 300);

    queue.enqueue('p1', 't1', 'tile-1', { '/form/title': 'H' });
    queue.enqueue('p1', 't1', 'tile-1', { '/form/title': 'Hi', '/form/body': 'B' });
    expect(sent).toHaveLength(0);

    await queue.flush('tile-1');
    expect(sent).toEqual([
      { iid: 'tile-1', patch: { '/form/title': 'Hi', '/form/body': 'B' } },
    ]);

    // Advancing timers afterwards should not double-send.
    await vi.advanceTimersByTimeAsync(500);
    expect(sent).toHaveLength(1);
  });

  it('sends automatically after debounce window expires', async () => {
    vi.useFakeTimers();
    const sent: Record<string, unknown>[] = [];
    const queue = new DraftSyncQueue(async (_pid, _tid, _iid, patch) => {
      sent.push(patch);
    }, 250);

    queue.enqueue('p1', 't1', 'tile-1', { '/form/x': 42 });
    await vi.advanceTimersByTimeAsync(300);
    expect(sent).toEqual([{ '/form/x': 42 }]);
  });
});

describe('parseWebLayoutOverrides', () => {
  it('returns nulls cleanly when no query overrides are present', () => {
    expect(parseWebLayoutOverrides()).toEqual({ layout: null, canvas: null });
  });
});
