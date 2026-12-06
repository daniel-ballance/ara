import type { DismissedSurface } from './canvasCommands';

export class NotificationState {
  toastTimer: number | null = null;
  toastSeq = 0;
  toastDeadlineMs = 0;
  toastRemainingMs = 0;
  undoTimer: number | null = null;
  undoDeadlineMs = 0;
  undoRemainingMs = 0;
  liveAnnouncement = $state('');
  toast = $state<{ id: number; text: string; tone: 'info' | 'warning' | 'error' } | null>(null);
  undoDismiss = $state<DismissedSurface | null>(null);
}
