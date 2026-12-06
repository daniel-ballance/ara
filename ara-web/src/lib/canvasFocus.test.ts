import { describe, expect, it } from 'vitest';
import { neighbourTileIndex, stageFocusTarget, tileIdFromTarget, tileIndexFromTarget } from './canvasFocus';

function root(found: Record<string, object>) {
  return { querySelector: (selector: string) => (found[selector] ?? null) as never, dataset: {} };
}

describe('Canvas stage focus recovery', () => {
  it('lands on the requested tile header, else the selected page tab, else the stage (never <body>)', () => {
    const header = { dataset: { tileIndex: '1' } };
    const tab = { dataset: {} };
    const headerSel = '[data-tile-focus][data-tile-index="1"]';
    const tabSel = '[role="tab"][aria-selected="true"]';
    expect(stageFocusTarget(root({ [headerSel]: header, [tabSel]: tab }), 1)).toBe(header);
    // `]` onto an empty page: no tile 0, so the selected page tab keeps focus (and `[`/`]` working).
    expect(stageFocusTarget(root({ [tabSel]: tab }), 0)).toBe(tab);
    const bare = root({});
    expect(stageFocusTarget(bare, 0)).toBe(bare);
    expect(stageFocusTarget(bare, null)).toBe(bare);
  });

  it('refocuses the neighbouring tile after a dismiss or move, or nothing when the page emptied', () => {
    expect(neighbourTileIndex(1, 3)).toBe(1);
    expect(neighbourTileIndex(3, 3)).toBe(2);
    expect(neighbourTileIndex(0, 1)).toBe(0);
    expect(neighbourTileIndex(0, 0)).toBeNull();
  });

  it('keeps the roving header on the tile that owns any focused inner control', () => {
    const article = { dataset: { tileIndex: '2', tileId: 'sf_c' } };
    const inner = { closest: (selector: string) => (selector.startsWith('article') ? article : null) };
    expect(tileIndexFromTarget(inner as never)).toBe(2);
    expect(tileIdFromTarget(inner as never)).toBe('sf_c');
    const outside = { closest: () => null };
    expect(tileIndexFromTarget(outside as never)).toBeNull();
    expect(tileIdFromTarget(null)).toBeNull();
  });
});
