import type { WorkbenchStore } from './stores/workbench.svelte';

/** Server defaults and the user's current pane choice share one responsive layout. */
export function createCanvasView(store: WorkbenchStore, width: () => number) {
  const compact = $derived(width() < 928);
  const canvasFirst = $derived(store.webLayout === 'canvas-first');
  const hasTiles = $derived(store.canvasTiles.length > 0);
  const available = $derived(canvasFirst || hasTiles || store.stageOpen);
  const pinned = $derived(canvasFirst || (store.stageOpen && hasTiles));
  // Expanding a thread's Canvas should never turn future empty threads into blank Canvases.
  let expandedThread = $state.raw<WorkbenchStore['activeThread'] | null>(null);
  const expanded = $derived(canvasFirst ? !store.copilotOpen : expandedThread === store.activeThread);
  const tabActive = $derived(compact && available && (canvasFirst || store.stageMobileTab === 'canvas'));

  return {
    get mode(): 'tabs' | 'split' { return compact ? 'tabs' : 'split'; },
    get available() { return available; },
    get pinned() { return pinned; },
    get tabActive() { return tabActive; },
    get canvasOnly() { return !compact && pinned && expanded; },
    get split() { return !compact && pinned && !expanded; },

    toggleChat() {
      if (canvasFirst) store.toggleCopilot();
      else expandedThread = expanded ? null : store.activeThread;
      store.setStageMobileTab('canvas');
    },

    close() {
      expandedThread = null;
      if (canvasFirst) store.toggleWebLayout();
      store.closeStage();
    },

    selectTab(tab: 'chat' | 'canvas') {
      if (tab === 'chat') {
        expandedThread = null;
        if (canvasFirst) {
          store.toggleWebLayout();
          // Preserve a route back to an empty, server-provided Canvas.
          store.stageOpen = true;
        }
      }
      store.setStageMobileTab(tab);
    },
  };
}
