// Lazy chunk: Canvas co-driving runtime (page/tile/template commands, debounced draft sync, and
// surface actions). Loaded on first Canvas open, template action, surface edit, or surface action
// via `CanvasRuntimeHandle`, so an empty-chat cold load never pays for it.
export { CanvasCommands } from './canvasCommands';
export { createDraftSyncQueue } from './canvasDraftSync';
export { confirmPendingToolAction, triggerA2UIAction, triggerSurfaceAction } from './surfaceActions';
