<script lang="ts">
  import type { Snippet } from 'svelte';
  import { attachBackdropLightDismiss } from '../lib/sheet';
  import { store } from '../lib/state.svelte';
  import type { ShellOverlayState } from '../lib/shellEvents';
  import AddProjectDialog from './AddProjectDialog.svelte';
  import CanvasToolConfirmDialog from './CanvasToolConfirmDialog.svelte';
  import CommandPalette from './CommandPalette.svelte';
  import ModelDialog from './ModelDialog.svelte';
  import SaveCanvasTemplateDialog from './SaveCanvasTemplateDialog.svelte';
  import SettingsDialog from './SettingsDialog.svelte';

  interface Props {
    overlays: ShellOverlayState;
    mobileDrawerEl?: HTMLDialogElement;
    sidebar: Snippet;
    allWorkExpanded: boolean;
    hasMessages: boolean;
    activeSettled: boolean;
    canSettleThread: boolean;
    focusComposer: () => void;
    openModelPicker: () => void;
    handleSubmitPrompt: (text: string) => void;
    toggleAllWork: () => void;
    toggleSettleActiveThread: () => void;
  }

  let {
    overlays, mobileDrawerEl = $bindable(), sidebar, allWorkExpanded, hasMessages,
    activeSettled, canSettleThread, focusComposer, openModelPicker, handleSubmitPrompt,
    toggleAllWork, toggleSettleActiveThread,
  }: Props = $props();

  $effect(() => {
    if (!mobileDrawerEl) return;
    return attachBackdropLightDismiss(mobileDrawerEl);
  });
</script>

<!-- Mobile Sessions Navigation Drawer (native modal <dialog>) -->
<dialog
  bind:this={mobileDrawerEl}
  class="drawer-dialog"
  {...{ closedby: 'any' } as Record<string, string>}
  aria-label="Projects and threads drawer"
  onclose={() => {
    if (mobileDrawerEl) mobileDrawerEl.returnValue = '';
  }}
>
  {@render sidebar()}
</dialog>

<CommandPalette
  open={overlays.paletteOpen}
  hubEnabled={store.hubEnabled}
  projects={store.projects}
  projectSessions={store.projectSessions}
  activeProjectId={store.activeProjectId}
  attentionThreads={store.attentionThreads}
  runningThreads={store.runningThreads}
  models={store.models}
  activeModel={store.modelLabel}
  activeModelDisplayName={store.modelDisplayName}
  reasoningEffort={store.reasoningEffort}
  permissionMode={store.permissionMode}
  commands={store.commands}
  customThemes={store.customThemes}
  canvasTemplates={store.canvasTemplates}
  hasSaveableCanvasTiles={store.hasSaveableCanvasTiles}
  sidebarCollapsed={store.sidebarCollapsed}
  filesDrawerOpen={store.filesDrawerOpen}
  {allWorkExpanded}
  {hasMessages}
  isRunning={store.isRunning}
  onClose={() => {
    overlays.paletteOpen = false;
  }}
  onQuickWork={(prompt) => {
    void store.startQuickWork(prompt);
    focusComposer();
  }}
  onNewSession={() => {
    store.newSession();
    focusComposer();
  }}
  onNewThreadInProject={(pid) => {
    void store.startNewThreadInProject(pid);
    focusComposer();
  }}
  onAddProject={() => {
    overlays.addProjectDialogOpen = true;
  }}
  onForkSession={() => void store.forkActiveSession()}
  {canSettleThread}
  threadSettled={activeSettled}
  onToggleSettle={toggleSettleActiveThread}
  onCompactThread={() => void store.compactActiveThread()}
  onExportThread={(fmt) => void store.exportActiveThread(fmt)}
  onIsolateWorktree={() => void store.isolateActiveThreadWorktree()}
  onToggleFilesDrawer={() => {
    store.toggleFilesDrawer();
  }}
  onSelectSession={(pid, id) => void store.openSession(id, pid)}
  onSelectModel={(ref) => void store.selectModel(ref)}
  onSetReasoningEffort={(effort) => void store.selectReasoningEffort(effort)}
  onSetPermissionMode={(mode) => void store.selectPermissionMode(mode)}
  onRunCommand={(cmd) => handleSubmitPrompt(cmd)}
  onToggleSidebar={() => store.toggleSidebar()}
  onToggleAllWork={toggleAllWork}
  onSetTheme={(t) => store.setTheme(t)}
  onSetPreset={(p) => store.setPreset(p)}
  onOpenSettings={() => {
    overlays.settingsDialogOpen = true;
  }}
  onOpenModelDialog={openModelPicker}
  onApplyCanvasTemplate={(name) => void store.applyCanvasTemplate(name)}
  onOpenSaveCanvasTemplate={() => {
    void store.refreshCanvasTemplates();
    store.saveCanvasTemplateDialogOpen = true;
  }}
/>

<SaveCanvasTemplateDialog
  open={store.saveCanvasTemplateDialogOpen}
  tileCount={store.canvasTiles.filter((t) => t.ownerKind === 'model' && t.payload.kind === 'a2ui').length}
  pages={store.canvasPages}
  activePageId={store.activeCanvasPageId}
  existingTemplates={store.canvasTemplates}
  onClose={() => {
    store.saveCanvasTemplateDialogOpen = false;
  }}
  onSave={(input) => store.saveCanvasTemplate(input)}
/>

<CanvasToolConfirmDialog
  pending={store.pendingToolConfirmation}
  onConfirm={() => void store.confirmPendingToolAction()}
  onCancel={() => store.cancelPendingToolAction()}
/>

<AddProjectDialog
  open={overlays.addProjectDialogOpen}
  onClose={() => {
    overlays.addProjectDialogOpen = false;
  }}
  onBrowse={(path) => store.browseFsDirs(path)}
  onAdd={(input, instructions) => store.addProjectWorkspace(input, instructions)}
  onFetchAgents={(path) => store.loadAgentChoices(path)}
/>

<ModelDialog
  open={overlays.modelDialogOpen}
  activeModel={store.modelLabel}
  models={store.models}
  loading={store.modelsLoading}
  onClose={() => {
    overlays.modelDialogOpen = false;
  }}
  onSelect={(ref) => store.selectModel(ref)}
/>

<SettingsDialog
  open={overlays.settingsDialogOpen}
  authToken={store.authToken}
  authRequired={store.authRequired}
  theme={store.theme}
  preset={store.preset}
  customThemes={store.customThemes}
  customizationStyles={store.customizationStyles}
  customizationScripts={store.customizationScripts}
  customizationErrors={store.customizationErrors}
  permissionMode={store.permissionMode}
  workspaceName={store.workspaceName}
  plugins={store.plugins}
  pluginErrors={store.pluginErrors}
  untrustedItems={store.untrustedItems}
  extensionsSnapshot={store.extensionsSnapshot}
  extensionsLoading={store.extensionsLoading}
  extensionsError={store.extensionsError}
  extensionsBusyKey={store.extensionsBusyKey}
  onClose={() => {
    overlays.settingsDialogOpen = false;
  }}
  rememberToken={store.rememberAuthToken}
  autoSettleDays={store.autoSettleDays}
  sidebarLayout={store.sidebarLayout}
  onSidebarLayoutChange={(layout) => store.setSidebarLayout(layout)}
  onAutoSettleChange={(days) => store.setAutoSettleDays(days)}
  onPermissionModeChange={(mode) => void store.selectPermissionMode(mode)}
  onSaveToken={(token, remember) => {
    store.setAuthToken(token, remember);
    void store.connect();
  }}
  onThemeChange={(choice) => store.setTheme(choice)}
  onPresetChange={(choice) => store.setPreset(choice)}
  onReloadPlugins={() => void store.reloadServerPlugins()}
  onRefreshExtensions={() => void store.loadExtensionsSnapshot()}
  onTogglePlugin={(name, enabled, scope) => void store.togglePluginEnabled(name, enabled, scope)}
  onToggleMcpServer={(name, enabled, scope) => void store.toggleMcpServerEnabled(name, enabled, scope)}
  onConnectMcpServer={(name, reconnect) => void store.connectMcp(name, reconnect)}
  onReconnectAllMcp={() => void store.reconnectAllMcp()}
  onTrustWorkspace={(scope) => void store.trustActiveWorkspace(scope)}
  onRevokeTrust={() => void store.revokeActiveWorkspaceTrust()}
/>
