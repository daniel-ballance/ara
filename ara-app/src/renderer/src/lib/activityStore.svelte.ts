import type { CanvasActivityEvent } from '@ara/ui/protocol/canvas';
import { SvelteMap } from 'svelte/reactivity';

const priority = { running: 3, failed: 2, completed: 1, cancelled: 0 };

export class ActivityStore {
  private activities = new SvelteMap<string, CanvasActivityEvent>();
  private timers = new Map<string, ReturnType<typeof setTimeout>>();

  handle(event: CanvasActivityEvent): void {
    if (!event || !event.threadId || !event.instanceId || !event.callId || !Object.hasOwn(priority, event.phase)) return;
    const key = JSON.stringify([event.threadId, event.instanceId, event.callId]);
    const previous = this.activities.get(key);
    if (previous?.phase === event.phase || (previous && event.phase === 'running')) return;
    this.clearTimer(key);
    if (event.phase === 'cancelled') {
      this.activities.delete(key);
      return;
    }
    this.activities.set(key, event);
    if (event.phase === 'completed' || event.phase === 'failed') {
      this.timers.set(key, setTimeout(() => {
        this.activities.delete(key);
        this.timers.delete(key);
      }, event.phase === 'failed' ? 12_000 : 4_000));
    }
  }

  forTile(instanceId: string, threadIds: string[]): CanvasActivityEvent | undefined {
    let best: CanvasActivityEvent | undefined;
    for (const event of this.activities.values()) {
      if (event.instanceId === instanceId && threadIds.includes(event.threadId) &&
          (!best || priority[event.phase] >= priority[best.phase])) best = event;
    }
    return best;
  }

  private clearTimer(key: string): void {
    const timer = this.timers.get(key);
    if (timer) clearTimeout(timer);
    this.timers.delete(key);
  }

  destroy(): void {
    for (const timer of this.timers.values()) clearTimeout(timer);
    this.timers.clear();
    this.activities.clear();
  }
}
