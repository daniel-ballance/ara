// Lazy chunk: modal overlays and side drawers, fetched together the first time any one opens.
// Registers the non-shell icon table so this chunk's icons render synchronously on first mount.
import '../../lib/iconsLazy';
export { default as AddProjectDialog } from '../AddProjectDialog.svelte';
export { default as BotBoardView } from '../BotBoardView.svelte';
export { default as BotsDialog } from '../BotsDialog.svelte';
export { default as CanvasToolConfirmDialog } from '../CanvasToolConfirmDialog.svelte';
export { default as CommandPalette } from '../CommandPalette.svelte';
export { default as FilesDrawer } from '../FilesDrawer.svelte';
export { default as ModelDialog } from '../ModelDialog.svelte';
export { default as ProjectContextDrawer } from '../ProjectContextDrawer.svelte';
export { default as SaveCanvasTemplateDialog } from '../SaveCanvasTemplateDialog.svelte';
export { default as SettingsDialog } from '../SettingsDialog.svelte';
