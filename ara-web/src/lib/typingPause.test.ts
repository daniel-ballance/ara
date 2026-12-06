import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { createTypingPauseTrigger } from './typingPause';

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal('requestIdleCallback', undefined);
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it('arms one timer per pause window instead of one per keystroke, and fires after typing pauses', () => {
  const fn = vi.fn();
  const trigger = createTypingPauseTrigger(fn, 350, () => Date.now());
  const setTimeoutSpy = vi.spyOn(globalThis, 'setTimeout');
  for (let i = 0; i < 10; i++) {
    trigger.poke();
    vi.advanceTimersByTime(30);
  }
  expect(setTimeoutSpy).toHaveBeenCalledTimes(1);
  expect(fn).not.toHaveBeenCalled();
  vi.advanceTimersByTime(349);
  expect(fn).toHaveBeenCalledTimes(1);
  trigger.poke();
  vi.advanceTimersByTime(1000);
  expect(fn).toHaveBeenCalledTimes(1);
});

it('warms immediately on send intent (fast typist) without leaving the pause timer behind', () => {
  const fn = vi.fn();
  const trigger = createTypingPauseTrigger(fn, 350, () => Date.now());
  trigger.poke();
  vi.advanceTimersByTime(100);
  trigger.now();
  expect(fn).toHaveBeenCalledTimes(1);
  expect(vi.getTimerCount()).toBe(0);
  trigger.now();
  expect(fn).toHaveBeenCalledTimes(1);
});

it('cancel() tears down the pending warm-up', () => {
  const fn = vi.fn();
  const trigger = createTypingPauseTrigger(fn, 350, () => Date.now());
  trigger.poke();
  trigger.cancel();
  expect(vi.getTimerCount()).toBe(0);
  vi.advanceTimersByTime(1000);
  expect(fn).not.toHaveBeenCalled();
});
