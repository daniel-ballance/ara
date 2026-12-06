import { describe, expect, it } from 'vitest';
import { canvasKeyAction, type CanvasKeyContext } from './canvasKeyboard';

const header = { tagName: 'BUTTON', closest: () => null };
const grid: CanvasKeyContext = {
  tileIndex: 1, tileCount: 3, focusedView: false, pageIds: ['main', 'ops', 'notes'], activePageId: 'main',
};

function key(k: string, target: object | null = header, extra: Partial<KeyboardEvent> = {}) {
  return {
    key: k, target: target as EventTarget | null, altKey: false, ctrlKey: false, metaKey: false,
    defaultPrevented: false, isComposing: false, ...extra,
  };
}

describe('Canvas tile keyboard navigation', () => {
  it('moves between tile headers with arrows and j/k, clamped at both ends', () => {
    for (const k of ['ArrowRight', 'ArrowDown', 'j']) expect(canvasKeyAction(key(k), grid)).toEqual({ kind: 'tile', index: 2 });
    for (const k of ['ArrowLeft', 'ArrowUp', 'k']) expect(canvasKeyAction(key(k), grid)).toEqual({ kind: 'tile', index: 0 });
    expect(canvasKeyAction(key('j'), { ...grid, tileIndex: 2 })).toEqual({ kind: 'tile', index: 2 });
    expect(canvasKeyAction(key('k'), { ...grid, tileIndex: 0 })).toEqual({ kind: 'tile', index: 0 });
    expect(canvasKeyAction(key('Home'), grid)).toEqual({ kind: 'tile', index: 0 });
    expect(canvasKeyAction(key('End'), grid)).toEqual({ kind: 'tile', index: 2 });
  });

  it('only moves between tiles from a tile header in the grid view', () => {
    expect(canvasKeyAction(key('ArrowRight'), { ...grid, tileIndex: null })).toBeNull();
    expect(canvasKeyAction(key('j'), { ...grid, focusedView: true })).toBeNull();
    // Enter/Space are native activations of the header button (toggle maximize), not mapped here.
    expect(canvasKeyAction(key('Enter'), grid)).toBeNull();
    expect(canvasKeyAction(key(' '), grid)).toBeNull();
  });

  it('switches pages with [ and ] (wrapping, like the TUI) only when several pages exist', () => {
    expect(canvasKeyAction(key(']'), grid)).toEqual({ kind: 'page', pageId: 'ops' });
    expect(canvasKeyAction(key('['), grid)).toEqual({ kind: 'page', pageId: 'notes' });
    expect(canvasKeyAction(key(']'), { ...grid, activePageId: 'notes' })).toEqual({ kind: 'page', pageId: 'main' });
    expect(canvasKeyAction(key(']', null), { ...grid, tileIndex: null })).toEqual({ kind: 'page', pageId: 'ops' });
    expect(canvasKeyAction(key(']'), { ...grid, pageIds: ['main'] })).toBeNull();
    // The stage passes no page ids when it cannot select pages, so `[`/`]` are left alone (no preventDefault).
    expect(canvasKeyAction(key(']'), { ...grid, pageIds: [] })).toBeNull();
  });

  it('exits the maximized tile on Escape, and leaves Escape alone in the grid', () => {
    expect(canvasKeyAction(key('Escape'), { ...grid, focusedView: true, tileIndex: null })).toEqual({ kind: 'exit-focus' });
    expect(canvasKeyAction(key('Escape'), grid)).toBeNull();
  });

  it('never takes keys from inputs, textareas, selects, or contenteditable inside tiles', () => {
    const targets = [
      { tagName: 'INPUT' }, { tagName: 'textarea' }, { tagName: 'SELECT' },
      { tagName: 'DIV', isContentEditable: true },
    ];
    const ctx = { ...grid, focusedView: true };
    for (const target of targets) {
      for (const k of ['ArrowRight', 'ArrowLeft', 'j', 'k', '[', ']', 'Escape', 'Home']) {
        expect(canvasKeyAction(key(k, target), { ...ctx, focusedView: k === 'Escape' })).toBeNull();
        expect(canvasKeyAction(key(k, target), grid)).toBeNull();
      }
    }
  });

  it('leaves keys alone inside open menus/dialogs, with modifiers, while composing, or once handled', () => {
    const inMenu = { tagName: 'BUTTON', closest: (sel: string) => (sel.includes('[role="menu"]') ? {} : null) };
    expect(canvasKeyAction(key('Escape', inMenu), { ...grid, focusedView: true })).toBeNull();
    expect(canvasKeyAction(key(']', inMenu), grid)).toBeNull();
    expect(canvasKeyAction(key('j', header, { metaKey: true }), grid)).toBeNull();
    expect(canvasKeyAction(key('[', header, { ctrlKey: true }), grid)).toBeNull();
    expect(canvasKeyAction(key('j', header, { isComposing: true }), grid)).toBeNull();
    expect(canvasKeyAction(key('ArrowRight', header, { defaultPrevented: true }), grid)).toBeNull();
  });
});
