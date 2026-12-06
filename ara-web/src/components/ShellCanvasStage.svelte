<script lang="ts">
  import { store } from '../lib/state.svelte';
  import { lazyCanvasStage } from '../lib/lazyComponents';
  import LazyMount from './LazyMount.svelte';

  let { stageRenderMode, withScrollAnchorPreserved }: {
    stageRenderMode: 'split' | 'tabs' | 'app';
    withScrollAnchorPreserved: (fn: () => void) => void;
  } = $props();
</script>

<LazyMount component={lazyCanvasStage}>
  {#snippet children(CanvasStage)}
    <CanvasStage
      tiles={store.activePageCanvasTiles}
      layout={store.canvasLayout}
      pages={store.canvasPages}
      activePageId={store.activeCanvasPageId}
      unreadByPage={store.canvasUnreadByPage}
      activityByInstance={store.canvasActivityByInstance}
      followAgent={store.followAgent}
      isAppLayout={store.webLayout === 'canvas-first'}
      copilotOpen={store.copilotOpen}
      focusedId={store.stageFocusedId}
      highlightedId={store.stageHighlightedId}
      mode={stageRenderMode}
      templates={store.canvasTemplates}
      hasSaveableTiles={store.hasSaveableCanvasTiles}
      getCustomRenderer={(kind) => store.customizations.getRenderer(kind)}
      customVersion={store.customizations.componentVersion}
      onClose={() =>
        stageRenderMode === 'tabs'
          ? store.setStageMobileTab('chat')
          : withScrollAnchorPreserved(() => store.closeStage())}
      onFocusTile={(id) => store.focusCanvasTile(id)}
      onReorder={(order) => void store.arrangeCanvas(order, undefined, store.activeCanvasPageId)}
      onResizeTile={(id, size) => void store.arrangeCanvas(undefined, { [id]: size })}
      onResetLayout={() => void store.resetCanvasLayout()}
      onDismissTile={(id) => void store.dismissSurface(id)}
      onAction={(iid, msg) => void store.triggerSurfaceAction(iid, msg)}
      onDataChange={(iid, nextModel) => store.updateManagedSurfaceDataModel(iid, nextModel)}
      onSelectPage={(pid) => store.selectCanvasPage(pid)}
      onCreatePage={(title, afterId) => void store.createCanvasPage(title, afterId)}
      onRenamePage={(pid, title) => void store.renameCanvasPage(pid, title)}
      onReorderPages={(pageOrder) => void store.reorderCanvasPages(pageOrder)}
      onRemovePage={(pid) => void store.removeCanvasPage(pid)}
      onMoveTileToPage={(iid, targetPid) => void store.moveCanvasTileToPage(iid, targetPid)}
      onApplyTemplate={(name, applyMode) =>
        void store.applyCanvasTemplate(name, applyMode ? { mode: applyMode } : undefined)}
      onOpenSaveTemplate={() => {
        void store.refreshCanvasTemplates();
        store.saveCanvasTemplateDialogOpen = true;
      }}
      onRefreshTemplates={() => void store.refreshCanvasTemplates()}
      onToggleFollowAgent={() => store.toggleFollowAgent()}
      onToggleAppLayout={() => store.toggleWebLayout({ compactViewport: stageRenderMode === 'tabs' })}
      onToggleCopilot={() => store.toggleCopilot()}
      onCopied={(msg) => store.announce(msg)}
    />
  {/snippet}
</LazyMount>
