import { expect, it, vi } from 'vitest';
import { CanvasRuntimeHandle } from './canvasRuntimeHandle';

// This file deliberately does not import `testHelpers` (which pre-warms the chunk): it starts cold.
function fakeBuild(log: string[]) {
  return vi.fn(() => ({
    commands: {} as never,
    draftSyncQueue: { flushAll: async () => { log.push('flush'); } } as never,
  }));
}

it('queues Canvas work behind the first lazy chunk load in call order, then runs synchronously', async () => {
  const log: string[] = [];
  const build = fakeBuild(log);
  const handle = new CanvasRuntimeHandle(build);
  expect(handle.current).toBeNull();

  const first = handle.run(() => log.push('enqueue-1'));
  const second = handle.run(() => log.push('enqueue-2'));
  const flushed = handle.flushDrafts();
  expect(log).toEqual([]);
  await Promise.all([first, second, flushed]);
  // A prompt sent while the chunk was loading still flushes the drafts queued before it.
  expect(log).toEqual(['enqueue-1', 'enqueue-2', 'flush']);
  expect(build).toHaveBeenCalledTimes(1);

  void handle.run(() => log.push('warm'));
  expect(log.at(-1)).toBe('warm');

  // Later stores find the shared chunk already in memory and instantiate on first access.
  const later = new CanvasRuntimeHandle(fakeBuild(log));
  expect(later.current).not.toBeNull();
});

