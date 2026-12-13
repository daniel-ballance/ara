import { render } from 'svelte/server';
import { expect, it } from 'vitest';
import type { SurfaceRecord } from '../lib/types';
import CanvasStage from './CanvasStage.svelte';

const tile = (instanceId: string, title: string): SurfaceRecord => ({
  instanceId, surfaceId: instanceId, ownerKind: 'model', placement: 'canvas', contentRev: 1, size: 'normal',
  payload: { kind: 'a2ui', title, components: [{ id: 'root', component: 'Column', children: [] }], dataModel: {} },
  stale: false, createdAt: '', updatedAt: '',
});

const noop = () => {};
function renderStage(focusedId: string | null) {
  return render(CanvasStage, { props: {
    tiles: [tile('sf_a', 'Alpha'), tile('sf_b', 'Beta'), tile('sf_c', 'Gamma')],
    layout: { order: ['sf_a', 'sf_b', 'sf_c'], layoutRev: 1, userArranged: false },
    focusedId, highlightedId: null, mode: 'split' as const,
    onClose: noop, onFocusTile: noop, onReorder: noop, onResizeTile: noop, onResetLayout: noop,
    onDismissTile: noop, onAction: noop, onDataChange: noop,
  } }).body;
}

const headers = (body: string) => [...body.matchAll(/<button[^>]*data-tile-focus="([^"]+)"[^>]*>/g)];

it('makes every tile header a keyboard target with exactly one in the Tab order (roving tabindex)', () => {
  const found = headers(renderStage(null));
  expect(found.map((m) => m[1])).toEqual(['sf_a', 'sf_b', 'sf_c']);
  expect(found.map((m) => /tabindex="(-?\d+)"/.exec(m[0])?.[1])).toEqual(['0', '-1', '-1']);
  expect(found.map((m) => /data-tile-index="(\d+)"/.exec(m[0])?.[1])).toEqual(['0', '1', '2']);
  for (const [tag] of found) expect(tag).toContain('aria-pressed="false"');
});

it('renders the maximized tile header as a pressed, focusable toggle back to the grid', () => {
  const found = headers(renderStage('sf_b'));
  expect(found).toHaveLength(1);
  expect(found[0][1]).toBe('sf_b');
  expect(found[0][0]).toContain('aria-pressed="true"');
  expect(found[0][0]).toContain('tabindex="0"');
  expect(found[0][0]).not.toContain('data-tile-index');
});

it('keeps view actions outside the tools popover and limits page following to multiple pages', () => {
  const stage = (multiple: boolean) => render(CanvasStage, { props: {
    tiles: [tile('sf_a', 'Alpha')],
    layout: { order: ['sf_a'], layoutRev: 1, userArranged: false },
    pages: multiple ? [{ id: 'main', title: 'Main', order: ['sf_a'] }, { id: 'b', title: 'Other', order: [] }] : [],
    focusedId: null, highlightedId: null, mode: 'split' as const,
    onClose: noop, onFocusTile: noop, onReorder: noop, onResizeTile: noop, onResetLayout: noop,
    onDismissTile: noop, onAction: noop, onDataChange: noop,
    onToggleChat: noop, onToggleFollowAgent: noop, onOpenSaveTemplate: noop, hasSaveableTiles: true,
  } }).body;
  const body = stage(true);
  expect(body).toContain('aria-label="Hide chat"');
  expect(body).toContain('aria-label="Close Canvas"');
  expect(body).toContain('Save as template');
  expect(body).toContain('Follow Ara across pages');
  expect(body).not.toContain('Drag to reorder');
  expect(stage(false)).not.toContain('Follow Ara across pages');
});
