import { expect, it, vi } from 'vitest';
import { LatestIntent } from './latestIntent';

function deferred() {
  let resolve!: () => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<void>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

it('runs only the latest intent once after the chunk loads (rapid clicks never open-then-close)', async () => {
  const gate = deferred();
  const load = vi.fn(() => gate.promise);
  const run = vi.fn();
  const intents = new LatestIntent<string>(load, run);
  intents.request('toggle');
  intents.request('toggle');
  intents.request('focus-last');
  expect(intents.waiting).toBe(true);
  gate.resolve();
  await gate.promise;
  await Promise.resolve();
  expect(load).toHaveBeenCalledTimes(1);
  expect(run.mock.calls).toEqual([['focus-last']]);
  expect(intents.waiting).toBe(false);
});

it('drops a deferred intent the guard rejects (keyboard open after focus moved away)', async () => {
  const run = vi.fn();
  let triggerFocused = true;
  const intents = new LatestIntent<{ viaKeyboard: boolean }>(() => Promise.resolve(), run,
    (intent) => !intent.viaKeyboard || triggerFocused);
  intents.request({ viaKeyboard: true });
  triggerFocused = false;
  await Promise.resolve();
  await Promise.resolve();
  expect(run).not.toHaveBeenCalled();
});

it('forgets the intent when the chunk fails, so the next request retries the load', async () => {
  const gate = deferred();
  const load = vi.fn(() => gate.promise);
  const intents = new LatestIntent<string>(load, vi.fn());
  intents.request('open');
  gate.reject(new Error('chunk'));
  await gate.promise.catch(() => {});
  await Promise.resolve();
  expect(intents.waiting).toBe(false);
  intents.request('open');
  expect(load).toHaveBeenCalledTimes(2);
});
