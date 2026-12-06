/**
 * Canvas keyboard navigation (lazy `canvas` chunk only): roving focus across tile headers, focused
 * (maximized) tile toggling, and TUI-style `[` / `]` page switching. Pure so it is unit-testable;
 * `CanvasStage` applies the resulting action.
 */

export type CanvasKeyAction =
  | { kind: 'tile'; index: number }
  | { kind: 'exit-focus' }
  | { kind: 'page'; pageId: string };

export interface CanvasKeyContext {
  /** Keyboard focus is on a tile header (its title button), at this index among visible tiles. */
  tileIndex: number | null;
  tileCount: number;
  /** A tile is currently maximized (focused view). */
  focusedView: boolean;
  pageIds: readonly string[];
  activePageId: string;
}

type KeyEventLike = Pick<KeyboardEvent, 'key' | 'altKey' | 'ctrlKey' | 'metaKey' | 'defaultPrevented' | 'isComposing'> & {
  target: EventTarget | null;
};

const NEXT_KEYS = new Set(['ArrowRight', 'ArrowDown', 'j']);
const PREV_KEYS = new Set(['ArrowLeft', 'ArrowUp', 'k']);

/** Structural element view (duck-typed so the mapping is testable without a DOM). */
interface ElementLike {
  tagName?: unknown;
  isContentEditable?: unknown;
  closest?: (selector: string) => unknown;
}

const TEXT_ENTRY_TAGS = new Set(['INPUT', 'TEXTAREA', 'SELECT']);

/** Text entry keeps every key (arrows, j/k, brackets, Escape) for itself. */
function isTextEntryTarget(target: EventTarget | null): boolean {
  const el = target as ElementLike | null;
  if (!el || typeof el.tagName !== 'string') return false;
  return el.isContentEditable === true || TEXT_ENTRY_TAGS.has(el.tagName.toUpperCase());
}

/** An open dialog, popover, or menu owns Escape (and the rest of the keyboard) while it is up. */
function overlayOwnsKeys(target: EventTarget | null): boolean {
  const el = target as ElementLike | null;
  if (typeof el?.closest === 'function' && el.closest('dialog, [role="menu"], [role="listbox"]')) return true;
  if (typeof document === 'undefined') return false;
  try {
    return Boolean(document.querySelector('dialog[open], [popover]:popover-open'));
  } catch {
    // Engines without `:popover-open` support cannot have an open popover.
    return Boolean(document.querySelector('dialog[open]'));
  }
}

function stepPage(ctx: CanvasKeyContext, delta: -1 | 1): CanvasKeyAction | null {
  if (ctx.pageIds.length < 2) return null;
  const current = Math.max(0, ctx.pageIds.indexOf(ctx.activePageId));
  const next = (current + delta + ctx.pageIds.length) % ctx.pageIds.length;
  return { kind: 'page', pageId: ctx.pageIds[next] };
}

function stepTile(ctx: CanvasKeyContext, key: string): CanvasKeyAction | null {
  if (ctx.tileIndex === null || ctx.focusedView || ctx.tileCount === 0) return null;
  let index: number;
  if (key === 'Home') index = 0;
  else if (key === 'End') index = ctx.tileCount - 1;
  else if (NEXT_KEYS.has(key)) index = Math.min(ctx.tileCount - 1, ctx.tileIndex + 1);
  else if (PREV_KEYS.has(key)) index = Math.max(0, ctx.tileIndex - 1);
  else return null;
  return { kind: 'tile', index };
}

/**
 * Map a keydown inside the Canvas stage to a navigation action, or `null` to leave it alone.
 * `Enter` / `Space` on a tile header are native button activations (toggle maximize), not here.
 */
export function canvasKeyAction(event: KeyEventLike, ctx: CanvasKeyContext): CanvasKeyAction | null {
  if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey) return null;
  if (isTextEntryTarget(event.target) || overlayOwnsKeys(event.target)) return null;
  if (event.key === '[') return stepPage(ctx, -1);
  if (event.key === ']') return stepPage(ctx, 1);
  if (event.key === 'Escape') return ctx.focusedView ? { kind: 'exit-focus' } : null;
  return stepTile(ctx, event.key);
}
