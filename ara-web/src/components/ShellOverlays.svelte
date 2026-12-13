<script lang="ts">
  import { onMount } from 'svelte';
  import type { Snippet } from 'svelte';
  import { attachBackdropLightDismiss } from '../lib/sheet';
  import { store } from '../lib/state.svelte';
  import type { ShellOverlayState } from '../lib/shellEvents';
  import { parseBotBoardUrl, type BotBoardTarget } from '../lib/api/bots';
  import {
    lazyAddProjectDialog,
    lazyBotBoardView,
    lazyBotsDialog,
    lazyCanvasToolConfirmDialog,
    lazyCommandPalette,
    lazyModelDialog,
    lazySaveCanvasTemplateDialog,
    lazySettingsDialog,
  } from '../lib/lazyComponents';
  import LazyMount from './LazyMount.svelte';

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
    overlays = $bindable(), mobileDrawerEl = $bindable(), sidebar, allWorkExpanded, hasMessages,
    activeSettled, canSettleThread, focusComposer, openModelPicker, handleSubmitPrompt,
    toggleAllWork, toggleSettleActiveThread,
  }: Props = $props();

  let activeBotBoard = $state<BotBoardTarget | null>(null);

  onMount(() => {
    const initial = parseBotBoardUrl(window.location.search);
    if (initial) activeBotBoard = initial;
  });

  function openBotBoard(botId: string, boardId: string): void {
    activeBotBoard = { botId, boardId };
    const url = new URL(window.location.href);
    url.searchParams.set('bot', botId);
    url.searchParams.set('board', boardId);
    window.history.replaceState({}, '', url.toString());
  }

  function closeBotBoard(): void {
    activeBotBoard = null;
    const url = new URL(window.location.href);
    url.searchParams.delete('bot');
    url.searchParams.delete('board');
    window.history.replaceState({}, '', url.toString());
  }

  $effect(() => {
    if (!mobileDrawerEl) return;
    return attachBackdropLightDismiss(mobileDrawerEl);
  });
</script>

<!-- Mobile Sessions Navigation Drawer (native modal <dialog>) -->
<dialog
  bind:this={mobileDrawerEl}
  class="drawer-dialog"
  closedby="any"
  aria-label="Projects and threads drawer"
  onclose={() => {
    if (mobileDrawerEl) mobileDrawerEl.returnValue = '';
  }}
>
  {@render sidebar()}
</dialog>

<LazyMount component={lazyCommandPalette} when={overlays.paletteOpen}>
  {#snippet children(CommandPalette)}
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
  {/snippet}
</LazyMount>

<LazyMount component={lazySaveCanvasTemplateDialog} when={store.saveCanvasTemplateDialogOpen}>
  {#snippet children(SaveCanvasTemplateDialog)}
    {@const saveableTiles = store.canvasTiles.filter((t) => t.ownerKind === 'model' && t.payload.kind === 'a2ui')}
    {@const isLiveTile = (t: (typeof saveableTiles)[number]) =>
      t.payload.kind === 'a2ui' && (
        Boolean(t.payload.recipeBinding) ||
        Object.values(t.payload.toolBindings ?? {}).some((b) => Boolean(b.onLoad))
      )}
    <SaveCanvasTemplateDialog
      open={store.saveCanvasTemplateDialogOpen}
      tileCount={saveableTiles.length}
      liveTileCount={saveableTiles.filter(isLiveTile).length}
      activePageLiveTileCount={saveableTiles.filter(
        (t) => (t.pageId ?? 'main') === store.activeCanvasPageId && isLiveTile(t),
      ).length}
      pages={store.canvasPages}
      activePageId={store.activeCanvasPageId}
      existingTemplates={store.canvasTemplates}
      onClose={() => {
        store.saveCanvasTemplateDialogOpen = false;
      }}
      onSave={(input) => store.saveCanvasTemplate(input)}
    />
  {/snippet}
</LazyMount>

<LazyMount component={lazyCanvasToolConfirmDialog} when={store.pendingToolConfirmation !== null}>
  {#snippet children(CanvasToolConfirmDialog)}
    <CanvasToolConfirmDialog
      pending={store.pendingToolConfirmation}
      onConfirm={() => void store.confirmPendingToolAction()}
      onCancel={() => store.cancelPendingToolAction()}
    />
  {/snippet}
</LazyMount>

<LazyMount component={lazyAddProjectDialog} when={overlays.addProjectDialogOpen}>
  {#snippet children(AddProjectDialog)}
    <AddProjectDialog
      open={overlays.addProjectDialogOpen}
      onClose={() => {
        overlays.addProjectDialogOpen = false;
      }}
      onBrowse={(path) => store.browseFsDirs(path)}
      onAdd={(input, instructions) => store.addProjectWorkspace(input, instructions)}
      onFetchAgents={(path) => store.loadAgentChoices(path)}
    />
  {/snippet}
</LazyMount>

<LazyMount component={lazyModelDialog} when={overlays.modelDialogOpen}>
  {#snippet children(ModelDialog)}
    <ModelDialog
      open={overlays.modelDialogOpen}
      activeModel={store.modelLabel}
      models={store.models}
      loading={store.modelsLoading}
      error={store.modelsError}
      onRetry={() => void store.refreshModels()}
      onClose={() => {
        overlays.modelDialogOpen = false;
      }}
      onSelect={(ref) => store.selectModel(ref)}
    />
  {/snippet}
</LazyMount>

<LazyMount component={lazySettingsDialog} when={overlays.settingsDialogOpen}>
  {#snippet children(SettingsDialog)}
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
  {/snippet}
</LazyMount>

<LazyMount component={lazyBotsDialog} when={Boolean(overlays.botsDialogOpen)}>
  {#snippet children(BotsDialog)}
    <BotsDialog
      open={Boolean(overlays.botsDialogOpen)}
      authToken={store.authToken}
      onClose={() => {
        overlays.botsDialogOpen = false;
      }}
      onOpenBoard={(botId, boardId) => openBotBoard(botId, boardId)}
    />
  {/snippet}
</LazyMount>

<LazyMount component={lazyBotBoardView} when={activeBotBoard !== null}>
  {#snippet children(BotBoardView)}
    {#if activeBotBoard}
      <BotBoardView
        botId={activeBotBoard.botId}
        boardId={activeBotBoard.boardId}
        authToken={store.authToken}
        onClose={closeBotBoard}
        onOpenBotsManager={() => {
          overlays.botsDialogOpen = true;
        }}
        onSwitchBot={(nextBotId, nextBoardId) => openBotBoard(nextBotId, nextBoardId)}
      />
    {/if}
  {/snippet}
</LazyMount>
