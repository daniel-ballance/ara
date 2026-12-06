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


type RuntimeModule = typeof import('./canvasRuntime');

function gatedLoader() {
  const gate: { resolve: (m: RuntimeModule) => void; reject: (e: unknown) => void } = { resolve: () => {}, reject: () => {} };
  const loader = {
    current: null as RuntimeModule | null,
    load: vi.fn(() => new Promise<RuntimeModule>((resolve, reject) => {
      gate.resolve = (m) => { loader.current = m; resolve(m); };
      gate.reject = reject;
    })),
  };
  return { loader, gate };
}

function draftBuild(log: string[]) {
  return () => ({
    commands: {} as never,
    draftSyncQueue: {
      enqueue: (target: { instanceId: string }) => log.push('enqueue:' + target.instanceId),
      flushAll: async () => { log.push('flush'); },
      clear: () => log.push('clear'),
    } as never,
  });
}

const target = (instanceId: string) => ({ threadKey: 'p::t', projectId: 'p', threadId: 't', instanceId });
const diff = { patch: { '/a': 1 }, deletes: [] };

it('reset() invalidates work queued before the chunk lands, so nothing runs or syncs after disconnect', async () => {
  const log: string[] = [];
  const { loader, gate } = gatedLoader();
  const handle = new CanvasRuntimeHandle(draftBuild(log), { loader });
  const queued = handle.run(() => log.push('command'));
  handle.enqueueDraft(target('sf_1'), diff);
  handle.reset();
  gate.resolve({} as RuntimeModule);
  await expect(queued).resolves.toBeUndefined();
  expect(log).toEqual([]);
  expect(handle.queuedDraftCount).toBe(0);
  // Work issued after the reset still runs normally.
  handle.enqueueDraft(target('sf_2'), diff);
  expect(log).toEqual(['enqueue:sf_2']);
});

it('reports a failed chunk load once, keeps buffered drafts, rejects flushDrafts, and drains on retry', async () => {
  const log: string[] = [];
  const onLoadError = vi.fn();
  const { loader, gate } = gatedLoader();
  const handle = new CanvasRuntimeHandle(draftBuild(log), { loader, onLoadError });
  handle.enqueueDraft(target('sf_1'), diff);
  const command = handle.run(() => log.push('command'));
  const flushed = handle.flushDrafts();
  gate.reject(new Error('chunk 404'));

  // `void store.xCanvas()` callers never see an unhandled rejection; the user is told once.
  await expect(command).resolves.toBeUndefined();
  await expect(flushed).rejects.toThrow('chunk 404');
  expect(onLoadError).toHaveBeenCalledTimes(1);
  expect(handle.queuedDraftCount).toBe(1);
  expect(log).toEqual([]);

  const retried = handle.flushDrafts();
  gate.resolve({} as RuntimeModule);
  await retried;
  expect(log).toEqual(['enqueue:sf_1', 'flush']);
  expect(handle.queuedDraftCount).toBe(0);
  expect(loader.load).toHaveBeenCalledTimes(2);
});
