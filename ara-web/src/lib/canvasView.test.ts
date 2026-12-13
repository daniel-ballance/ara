import { expect, it } from 'vitest';
import { createCanvasView } from './canvasView.svelte';
import { fakeServer } from './stores/testHelpers';

const harness = fakeServer();

it('uses the same resizable split for a docked server Canvas and restores it after hiding chat', () => {
  const store = harness.workbench;
  store.webLayout = 'canvas-first';
  store.copilotOpen = true;
  const view = createCanvasView(store, () => 928);
  expect(view.split).toBe(true);
  view.toggleChat();
  expect(view.canvasOnly).toBe(true);
  expect(view.split).toBe(false);
  view.toggleChat();
  expect(view.split).toBe(true);
  view.close();
  expect(view.pinned).toBe(false);
  expect(store.webLayout).toBe('chat-first');
});

it('keeps chat accessible when a compact empty Canvas is supplied by the server', () => {
  const store = harness.workbench;
  store.webLayout = 'canvas-first';
  store.stageMobileTab = 'canvas';
  const view = createCanvasView(store, () => 390);
  expect(view.tabActive).toBe(true);
  expect(view.canvasOnly).toBe(false);
  expect(view.split).toBe(false);
  view.selectTab('chat');
  expect(view.tabActive).toBe(false);
  expect(view.available).toBe(true);
  view.selectTab('canvas');
  expect(view.tabActive).toBe(true);
});

it('expands a regular Canvas without changing the layout default for empty threads', () => {
  const store = harness.workbench;
  store.stageOpen = true;
  const thread = store.activeThread;
  thread.applySurfacesProjection({
    schemaVersion: 1, threadId: thread.id, canvasRev: 1,
    surfaces: [{
      instanceId: 'a', surfaceId: 'a', ownerKind: 'model', placement: 'canvas', contentRev: 1,
      size: 'normal', stale: false, createdAt: '', updatedAt: '',
      payload: { kind: 'a2ui', components: [], dataModel: {} },
    }],
    layout: { order: ['a'], layoutRev: 1, userArranged: false },
  });
  const view = createCanvasView(store, () => 1200);
  expect(view.split).toBe(true);
  view.toggleChat();
  expect(view.canvasOnly).toBe(true);
  expect(store.webLayout).toBe('chat-first');
  view.close();
  expect(view.canvasOnly).toBe(false);
  expect(view.available).toBe(true);
});
