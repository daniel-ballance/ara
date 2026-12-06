/**
 * Canvas stage focus recovery (lazy `canvas` chunk only). Duck-typed over the DOM so the rules are
 * unit-testable: keyboard focus must never fall to `<body>` when a page switch lands on an empty page
 * or when the focused tile is dismissed / moved to another page.
 */

interface FocusableLike {
  focus?: (options?: FocusOptions) => void;
  dataset?: Record<string, string | undefined>;
}

interface QueryRootLike extends FocusableLike {
  querySelector: (selector: string) => FocusableLike | null;
}

interface ClosestLike {
  closest?: (selector: string) => FocusableLike | null;
}

/** Index of the grid tile containing `target` (its header or any inner control), else `null`. */
export function tileIndexFromTarget(target: EventTarget | null): number | null {
  const article = (target as ClosestLike | null)?.closest?.('article[data-tile-index]');
  const raw = article?.dataset?.tileIndex;
  return raw === undefined ? null : Number(raw);
}

/** Instance id of the tile containing `target`, else `null`. */
export function tileIdFromTarget(target: EventTarget | null): string | null {
  return (target as ClosestLike | null)?.closest?.('article[data-tile-id]')?.dataset?.tileId ?? null;
}

/** After removing the tile at `removedIndex`, the neighbour to focus (the next one, else the last). */
export function neighbourTileIndex(removedIndex: number, remaining: number): number | null {
  if (remaining <= 0) return null;
  return Math.min(Math.max(0, removedIndex), remaining - 1);
}

/**
 * Where keyboard focus should land inside the stage: the tile header at `tileIndex`, else the
 * selected page tab, else the stage itself (a `tabindex="-1"` landmark).
 */
export function stageFocusTarget(root: QueryRootLike, tileIndex: number | null): FocusableLike {
  const header = tileIndex === null ? null : root.querySelector(`[data-tile-focus][data-tile-index="${tileIndex}"]`);
  return header ?? root.querySelector('[role="tab"][aria-selected="true"]') ?? root;
}
