import { workbenchInternals } from './workbenchInternals';
import type { WorkbenchStore } from './workbench.svelte';

export function announce(this: WorkbenchStore, msg: string) {
  if (typeof document !== 'undefined') {
    const notify = (document as Document & { ariaNotify?: (text: string) => void }).ariaNotify;
    if (typeof notify === 'function') {
      try {
        notify.call(document, msg);
        return;
      } catch {
        // Fall back to live region below
      }
    }
  }
  this.liveAnnouncement = '';
  queueMicrotask(() => {
    this.liveAnnouncement = msg;
  });
}

export function scheduleToastTimeout(store: WorkbenchStore, id: number, durationMs: number) {
  const timers = store[workbenchInternals].notifications;
  if (typeof window === 'undefined') return;
  if (timers.toastTimer !== null) window.clearTimeout(timers.toastTimer);
  timers.toastRemainingMs = durationMs;
  timers.toastDeadlineMs = Date.now() + durationMs;
  timers.toastTimer = window.setTimeout(() => {
    if (store.toast?.id === id) store.toast = null;
    timers.toastTimer = null;
    timers.toastRemainingMs = 0;
  }, durationMs);
}

export function showToast(this: WorkbenchStore, text: string, tone: 'info' | 'warning' | 'error' = 'info') {
  const id = ++this[workbenchInternals].notifications.toastSeq;
  this.toast = { id, text, tone };
  this.announce(text);
  const durationMs = tone === 'error' ? 4800 : tone === 'warning' ? 3800 : 2600;
  scheduleToastTimeout(this, id, durationMs);
}

export function pauseToastTimer(this: WorkbenchStore) {
  const timers = this[workbenchInternals].notifications;
  if (timers.toastTimer !== null && typeof window !== 'undefined') {
    window.clearTimeout(timers.toastTimer);
    timers.toastTimer = null;
    timers.toastRemainingMs = Math.max(800, timers.toastDeadlineMs - Date.now());
  }
}

export function resumeToastTimer(this: WorkbenchStore) {
  const timers = this[workbenchInternals].notifications;
  if (!this.toast || timers.toastTimer !== null) return;
  const ms = timers.toastRemainingMs > 0 ? timers.toastRemainingMs : 1800;
  scheduleToastTimeout(this, this.toast.id, ms);
}

export function dismissToast(this: WorkbenchStore) {
  const timers = this[workbenchInternals].notifications;
  if (timers.toastTimer !== null && typeof window !== 'undefined') {
    window.clearTimeout(timers.toastTimer);
    timers.toastTimer = null;
  }
  timers.toastRemainingMs = 0;
  this.toast = null;
}

export function scheduleUndoTimeout(store: WorkbenchStore, durationMs: number) {
  const timers = store[workbenchInternals].notifications;
  if (typeof window === 'undefined') return;
  if (timers.undoTimer !== null) window.clearTimeout(timers.undoTimer);
  timers.undoRemainingMs = durationMs;
  timers.undoDeadlineMs = Date.now() + durationMs;
  timers.undoTimer = window.setTimeout(() => {
    store.undoDismiss = null;
    timers.undoTimer = null;
    timers.undoRemainingMs = 0;
  }, durationMs);
}

export function pauseUndoTimer(this: WorkbenchStore) {
  const timers = this[workbenchInternals].notifications;
  if (timers.undoTimer !== null && typeof window !== 'undefined') {
    window.clearTimeout(timers.undoTimer);
    timers.undoTimer = null;
    timers.undoRemainingMs = Math.max(1500, timers.undoDeadlineMs - Date.now());
  }
}

export function resumeUndoTimer(this: WorkbenchStore) {
  const timers = this[workbenchInternals].notifications;
  if (!this.undoDismiss || timers.undoTimer !== null) return;
  const ms = timers.undoRemainingMs > 0 ? timers.undoRemainingMs : 3000;
  scheduleUndoTimeout(this, ms);
}

export function dismissUndo(this: WorkbenchStore) {
  const timers = this[workbenchInternals].notifications;
  if (timers.undoTimer !== null && typeof window !== 'undefined') {
    window.clearTimeout(timers.undoTimer);
    timers.undoTimer = null;
  }
  timers.undoRemainingMs = 0;
  this.undoDismiss = null;
}
