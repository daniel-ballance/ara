import type { IconName } from './icons';
import { canTriage, type SidebarRow } from './threadLifecycle';

export interface SwipeState { key: string; x: number; dragging: boolean; armed: boolean }
export type SwipeAction = { id: 'settle' | 'unsettle' | 'wake' | 'snooze'; label: string; icon: IconName };

const SWIPE_ACTION_WIDTH = 60;
const SWIPE_COMMIT_RATIO = 0.6;

/** Left-to-right as revealed; the first one is what a full swipe does. */
export function swipeActionsFor(row: SidebarRow): SwipeAction[] {
  if (row.section === 'settled') return [{ id: 'unsettle', label: 'Un-settle', icon: 'undo-2' }];
  if (row.section === 'snoozed') return [{ id: 'wake', label: 'Wake', icon: 'alarm-clock-off' }];
  if (!canTriage(row.live)) return [];
  return [
    { id: 'settle', label: 'Settle', icon: 'check' },
    { id: 'snooze', label: 'Snooze', icon: 'clock' },
  ];
}

interface SwipeOptions {
  swipe: SwipeState | null;
  isRowBusy(key: string): boolean;
  onSettle(projectId: string, sessionId: string): void;
  onUnsettle(projectId: string, sessionId: string): void;
  onWake(projectId: string, sessionId: string): void;
  toggleMenu(key: string, mode: 'snooze'): void;
}

export function createThreadSwipe(options: SwipeOptions) {
  function runSwipeAction(row: SidebarRow, id: SwipeAction['id']) {
    const pid = row.projectId;
    const sid = row.session.session_id;
    options.swipe = null;
    if (id === 'settle') options.onSettle(pid, sid);
    else if (id === 'unsettle') options.onUnsettle(pid, sid);
    else if (id === 'wake') options.onWake(pid, sid);
    else options.toggleMenu(row.key, 'snooze');
  }

  let drag: {
    row: SidebarRow;
    pointerId: number;
    startX: number;
    startY: number;
    baseX: number;
    width: number;
    openWidth: number;
    locked: boolean;
  } | null = null;
  let suppressClickUntil = 0;

  function swipeStart(e: PointerEvent, row: SidebarRow) {
    if (e.pointerType !== 'touch' || options.isRowBusy(row.key)) return;
    if (e.target instanceof Element && e.target.closest('.swipe-actions')) return;
    const actions = swipeActionsFor(row);
    if (options.swipe && options.swipe.key !== row.key) options.swipe = null;
    if (actions.length === 0) return;
    drag = {
      row,
      pointerId: e.pointerId,
      startX: e.clientX,
      startY: e.clientY,
      baseX: options.swipe?.key === row.key ? options.swipe.x : 0,
      width: (e.currentTarget as HTMLElement).offsetWidth,
      openWidth: actions.length * SWIPE_ACTION_WIDTH,
      locked: false,
    };
  }

  function swipeMove(e: PointerEvent) {
    if (!drag || e.pointerId !== drag.pointerId) return;
    const dx = e.clientX - drag.startX;
    const dy = e.clientY - drag.startY;
    if (!drag.locked) {
      if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
      if (Math.abs(dx) <= Math.abs(dy) * 1.2) {
        drag = null; // a vertical scroll, not a swipe
        return;
      }
      drag.locked = true;
      (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    }
    const x = Math.max(-drag.width, Math.min(0, drag.baseX + dx));
    options.swipe = { key: drag.row.key, x, dragging: true, armed: -x >= drag.width * SWIPE_COMMIT_RATIO };
  }

  function swipeEnd(e: PointerEvent, cancelled = false) {
    if (!drag || e.pointerId !== drag.pointerId) return;
    const d = drag;
    drag = null;
    if (!d.locked) return;
    suppressClickUntil = Date.now() + 350;
    const x = options.swipe?.key === d.row.key ? options.swipe.x : 0;
    if (!cancelled && -x >= d.width * SWIPE_COMMIT_RATIO) {
      runSwipeAction(d.row, swipeActionsFor(d.row)[0].id);
    } else if (-x >= d.openWidth / 2) {
      options.swipe = { key: d.row.key, x: -d.openWidth, dragging: false, armed: false };
    } else {
      options.swipe = null;
    }
  }

  /** Swallow the click a swipe ends with, and let a tap on an open row just close it. */
  function swipeClickGuard(e: MouseEvent, rowKey: string) {
    const onAction = e.target instanceof Element && e.target.closest('.swipe-actions');
    if (Date.now() < suppressClickUntil || (options.swipe?.key === rowKey && !onAction)) {
      e.preventDefault();
      e.stopPropagation();
      if (!options.swipe?.dragging) options.swipe = null;
    }
  }

  return { swipeStart, swipeMove, swipeEnd, swipeClickGuard, runSwipeAction };
}
