/**
 * Trailing "typing paused" trigger for warming lazy chunks without touching keystroke frames.
 *
 * `poke()` on every keystroke only stamps the time: one timer is armed per pause window (re-armed for
 * the remainder when it fires early), instead of a clearTimeout/setTimeout pair per keystroke. Once
 * typing pauses the work runs in idle time. `now()` fires immediately (send intent: a fast typist
 * submitted before the pause elapsed), and `cancel()` tears every timer down. Fires at most once.
 */
export interface TypingPauseTrigger {
  poke(): void;
  now(): void;
  cancel(): void;
}

export function createTypingPauseTrigger(
  fn: () => void,
  pauseMs: number,
  clock: () => number = () => performance.now(),
): TypingPauseTrigger {
  let lastInput = 0;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let idleId: number | null = null;
  let fired = false;

  function cancel() {
    if (timer !== null) clearTimeout(timer);
    if (idleId !== null) cancelIdleCallback(idleId);
    timer = null;
    idleId = null;
  }

  function fire() {
    if (fired) return;
    cancel();
    fired = true;
    fn();
  }

  function arm(delayMs: number) {
    timer = setTimeout(() => {
      timer = null;
      const remaining = lastInput + pauseMs - clock();
      if (remaining > 0) arm(remaining);
      else if (typeof requestIdleCallback === 'function') idleId = requestIdleCallback(fire, { timeout: 1000 });
      else fire();
    }, delayMs);
  }

  return {
    poke() {
      if (fired) return;
      lastInput = clock();
      if (timer === null && idleId === null) arm(pauseMs);
    },
    now: fire,
    cancel,
  };
}
