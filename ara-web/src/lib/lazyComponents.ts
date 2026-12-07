import { lazyImport } from './lazyImport.svelte';

/**
 * Shared dynamic-import handles for every subtree that is not part of the initial empty-chat view.
 * Related subtrees share one barrel chunk (JS + scoped CSS) under `components/chunks/`, fetched
 * the first time any of them is needed (see `LazyMount`). Keep the initial shell (sidebar, header,
 * landing, composer) statically imported.
 */
const overlays = () => import('../components/chunks/overlays');
const canvas = () => import('../components/chunks/canvas');
const transcript = () => import('../components/chunks/transcript');
const menus = () => import('../components/chunks/menus');

// Overlays, modals & side drawers (ShellOverlays, App)
export const lazyCommandPalette = lazyImport(() => overlays().then((m) => m.CommandPalette));
export const lazySettingsDialog = lazyImport(() => overlays().then((m) => m.SettingsDialog));
export const lazyAddProjectDialog = lazyImport(() => overlays().then((m) => m.AddProjectDialog));
export const lazyBotBoardView = lazyImport(() => overlays().then((m) => m.BotBoardView));
export const lazyBotsDialog = lazyImport(() => overlays().then((m) => m.BotsDialog));
export const lazyModelDialog = lazyImport(() => overlays().then((m) => m.ModelDialog));
export const lazySaveCanvasTemplateDialog = lazyImport(
  () => overlays().then((m) => m.SaveCanvasTemplateDialog),
);
export const lazyCanvasToolConfirmDialog = lazyImport(
  () => overlays().then((m) => m.CanvasToolConfirmDialog),
);
export const lazyFilesDrawer = lazyImport(() => overlays().then((m) => m.FilesDrawer));
export const lazyProjectContextDrawer = lazyImport(
  () => overlays().then((m) => m.ProjectContextDrawer),
);

// Canvas & A2UI
export const lazyCanvasAppShell = lazyImport(() => canvas().then((m) => m.CanvasAppShell));
export const lazyCanvasStage = lazyImport(() => canvas().then((m) => m.CanvasStage));
export const lazyA2UISurface = lazyImport(() => canvas().then((m) => m.A2UISurface));

// Menus that exist only while open (ComposerChoiceMenu, ThreadRow)
export const lazyComposerChoiceSheet = lazyImport(() => menus().then((m) => m.ComposerChoiceSheet));
export const lazyThreadRowMenu = lazyImport(() => menus().then((m) => m.ThreadRowMenu));

// Transcript rows, composer cards & the row-grouping pipeline (editDiff/toolIntent/toolStep)
export const lazyMessageRow = lazyImport(() => transcript().then((m) => m.MessageRow));
export const lazyWorkGroup = lazyImport(() => transcript().then((m) => m.WorkGroup));
export const lazyInterruptCards = lazyImport(() => transcript().then((m) => m.InterruptCards));
export const lazyGroupTimelineRows = lazyImport(() => transcript().then((m) => m.groupTimelineRows));

/** Warm the transcript path (row grouping + message rows) before the first row needs it. */
export function preloadTranscript(): void {
  void Promise.all([lazyGroupTimelineRows.load(), lazyMessageRow.load()]).catch(() => {});
}
