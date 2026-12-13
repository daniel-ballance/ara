import {
  reqOptsFor,
  ConnectionState,
  connect,
  pollBackgroundProjectStatuses,
  disconnect,
  hydrateThread,
} from './connection.svelte';
import {
  loadActiveCustomizations, syncActiveWebCapabilities,
  compactActiveThread,
  exportActiveThread,
  isolateActiveThreadWorktree,
  refreshModels,
  selectModel,
  selectReasoningEffort,
  cycleReasoningEffort,
  selectPermissionMode,
} from './threadSettings';
import {
  upsertProjectSession,
  getSidebarProjectIds,
  refreshSessions,
  refreshSessionsForProject,
  startNewThreadInProject,
  startQuickWork,
  newSession,
  openSession,
  renameSession,
  togglePinSession,
  toggleArchiveSession,
  sessionSummary,
  removeSession,
  forkActiveSession,
  refreshProjects,
  addProjectWorkspace,
  removeProjectWorkspace,
  browseFsDirs,
} from './projectSessions';
import { workbenchInternals, DEFAULT_PROJECT_ID, SCRATCH_PROJECT_ID } from './workbenchInternals';
import {
  scheduleUndoTimeout,
  announce,
  showToast,
  pauseToastTimer,
  resumeToastTimer,
  dismissToast,
  pauseUndoTimer,
  resumeUndoTimer,
  dismissUndo,
} from './notifications';
import {
  syncThreadStatus,
  ThreadRegistryState,
  getActiveProject,
  getActiveThread,
  getRunningThreads,
  getAttentionThreads,
  getTotalAttentionCount,
  getTotalRunningCount,
  getDrawerActivity,
  ensureThread,
  getThreadStatus,
  syncDocumentTitle,
  selectThread,
  getThreadRunStartedAt,
  threadKey,
} from './threadRegistry.svelte';
import { startMultiplexedStream, connectProject } from './projectStream';
import {
  chatAgentFor,
  ChatContextState,
  getProjectMode,
  getChatAgent,
  getContextRequestOptions,
  getContextThreadId,
  getContextKey,
  getWorkspaceFiles,
  loadAgentChoices,
  loadChatAgentChoices,
  selectChatAgent,
  refreshContext,
  toggleFilesDrawer,
  refreshWorkspaceFiles,
} from './chatContext.svelte';
import { ProjectSessionState } from './projectSessionState.svelte';
import { NotificationState } from './notificationState.svelte';
import {
  sendPrompt,
  editQueueItem,
  removeQueueItem,
  withdrawLastQueueItem,
  cancelActiveRun,
  resolveInterrupts,
  submitAskUser,
  RunCommands,
  handleSlashCommand,
} from './runCommands';
import {
  toggleProjectExpanded,
  setAuthToken,
  setTheme,
  setPreset,
  toggleSidebar,
  applyThemeAttribute,
} from './workbenchAppearance';
import type { confirmPendingToolAction, triggerA2UIAction, triggerSurfaceAction } from './surfaceActions';
import {
  CanvasRuntimeHandle, cancelPendingToolAction, runCanvasCommand, runSurfaceAction, updateA2UIDataModel, updateManagedSurfaceDataModel,
  type CanvasRuntimeLoader,
} from './canvasRuntimeHandle';
import { CanvasResync } from './canvasResync';
import type { AGUIRequestOptions } from '../agui';
import { CustomizationManager } from '../customizations.svelte';
import type { DrawerActivity, SidebarLayout } from '../threadLifecycle';
import type {
  ProjectMode,
  AskUserPrompt,
  CanvasLayout,
  CanvasPage,
  CanvasTemplateSummary,
  CommandSpec,
  CustomThemeMeta,
  ExtensionsSnapshot,
  HealthResponse,
  InterruptPrompt,
  ModelChoice,
  PermissionMode,
  PluginLoadError,
  PluginSummary,
  PresetChoice,
  ProjectInfo,
  QueuedPrompt,
  ReasoningEffort,
  SessionSummary,
  StatusChip,
  SurfaceRecord,
  ThemeChoice,
  ThreadStatus,
  TranscriptItem,
  UsageTotals,
  WebAssetMeta,
} from '../types';
import { ThreadTriage } from './threadTriage.svelte';
import { CanvasStageState } from './stage.svelte';
import { ExtensionCommands, type ExtensionCommandsState } from './extensionCommands';
import type { ThreadStore } from './thread.svelte';
import type { CanvasCommands, CanvasTemplatesState } from './canvasCommands';
import {
  readRememberToken,
  readStoredPreset,
  readStoredScratchExpanded,
  readStoredSidebarCollapsed,
  readStoredTheme,
  readStoredToken,
} from './preferences';
import { DraftPersistence } from './draftPersistence';

export { SCRATCH_PROJECT_ID } from './workbenchInternals';

export interface WorkbenchStoreOptions {
  requestTimeoutMs?: number;
  streamOpenTimeoutMs?: number;
  streamStallTimeoutMs?: number;
  initialBackoffMs?: number;
  draftDebounceMs?: number;
  canvasRuntimeLoader?: CanvasRuntimeLoader;
}

export class WorkbenchStore {
  // Feature modules share these services without adding internal methods to the public API.
  readonly [workbenchInternals]: {
    chat: ChatContextState;
    connection: ConnectionState;
    registry: ThreadRegistryState;
    sessions: ProjectSessionState;
    notifications: NotificationState;
    stage: CanvasStageState;
    drafts: DraftPersistence;
    runCommands: RunCommands;
    threadTriage: ThreadTriage;
    canvas: CanvasRuntimeHandle;
    canvasResync: CanvasResync;
  };

  get connected() { return this[workbenchInternals].connection.connected; }
  set connected(value: ConnectionState['connected']) { this[workbenchInternals].connection.connected = value; }
  get connectionStatus() { return this[workbenchInternals].connection.connectionStatus; }
  set connectionStatus(value: ConnectionState['connectionStatus']) { this[workbenchInternals].connection.connectionStatus = value; }
  get authRequired() { return this[workbenchInternals].connection.authRequired; }
  set authRequired(value: ConnectionState['authRequired']) { this[workbenchInternals].connection.authRequired = value; }
  get connectionError() { return this[workbenchInternals].connection.connectionError; }
  set connectionError(value: ConnectionState['connectionError']) { this[workbenchInternals].connection.connectionError = value; }
  get contextDrawerOpen() { return this[workbenchInternals].chat.contextDrawerOpen; }
  set contextDrawerOpen(value: ChatContextState['contextDrawerOpen']) { this[workbenchInternals].chat.contextDrawerOpen = value; }
  get contextSnapshot() { return this[workbenchInternals].chat.contextSnapshot; }
  set contextSnapshot(value: ChatContextState['contextSnapshot']) { this[workbenchInternals].chat.contextSnapshot = value; }
  get contextError() { return this[workbenchInternals].chat.contextError; }
  set contextError(value: ChatContextState['contextError']) { this[workbenchInternals].chat.contextError = value; }
  get contextLoading() { return this[workbenchInternals].chat.contextLoading; }
  set contextLoading(value: ChatContextState['contextLoading']) { this[workbenchInternals].chat.contextLoading = value; }
  get chatAgentChoices() { return this[workbenchInternals].chat.chatAgentChoices; }
  set chatAgentChoices(value: ChatContextState['chatAgentChoices']) { this[workbenchInternals].chat.chatAgentChoices = value; }
  get filesDrawerOpen() { return this[workbenchInternals].chat.filesDrawerOpen; }
  set filesDrawerOpen(value: ChatContextState['filesDrawerOpen']) { this[workbenchInternals].chat.filesDrawerOpen = value; }
  get liveAnnouncement() { return this[workbenchInternals].notifications.liveAnnouncement; }
  set liveAnnouncement(value: NotificationState['liveAnnouncement']) { this[workbenchInternals].notifications.liveAnnouncement = value; }
  get toast() { return this[workbenchInternals].notifications.toast; }
  set toast(value: NotificationState['toast']) { this[workbenchInternals].notifications.toast = value; }
  get activeProjectId() { return this[workbenchInternals].registry.activeProjectId; }
  set activeProjectId(value: ThreadRegistryState['activeProjectId']) { this[workbenchInternals].registry.activeProjectId = value; }
  get activeThreadId() { return this[workbenchInternals].registry.activeThreadId; }
  set activeThreadId(value: ThreadRegistryState['activeThreadId']) { this[workbenchInternals].registry.activeThreadId = value; }
  get projectSessions() { return this[workbenchInternals].sessions.projectSessions; }
  set projectSessions(value: ProjectSessionState['projectSessions']) { this[workbenchInternals].sessions.projectSessions = value; }
  get projectFiles() { return this[workbenchInternals].chat.projectFiles; }
  set projectFiles(value: ChatContextState['projectFiles']) { this[workbenchInternals].chat.projectFiles = value; }
  get threadStatusMap() { return this[workbenchInternals].registry.threadStatusMap; }
  set threadStatusMap(value: ThreadRegistryState['threadStatusMap']) { this[workbenchInternals].registry.threadStatusMap = value; }
  get threadRunStartedMap() { return this[workbenchInternals].registry.threadRunStartedMap; }
  set threadRunStartedMap(value: ThreadRegistryState['threadRunStartedMap']) { this[workbenchInternals].registry.threadRunStartedMap = value; }
  get sessionsLoading() { return this[workbenchInternals].sessions.sessionsLoading; }
  set sessionsLoading(value: ProjectSessionState['sessionsLoading']) { this[workbenchInternals].sessions.sessionsLoading = value; }
  get undoDismiss() { return this[workbenchInternals].notifications.undoDismiss; }
  set undoDismiss(value: NotificationState['undoDismiss']) { this[workbenchInternals].notifications.undoDismiss = value; }

  authToken = $state(readStoredToken());

  rememberAuthToken = $state(readRememberToken());

  theme = $state<ThemeChoice>(readStoredTheme());

  preset = $state<PresetChoice>(readStoredPreset());

  sidebarCollapsed = $state(readStoredSidebarCollapsed());

  get projectMode(): ProjectMode { return getProjectMode.call(this); }

  get chatAgent(): string { return getChatAgent.call(this); }

  get contextRequestOptions(): AGUIRequestOptions { return getContextRequestOptions.call(this); }

  get contextThreadId(): string | undefined { return getContextThreadId.call(this); }

  get contextKey(): string { return getContextKey.call(this); }

  loadAgentChoices(...args: Parameters<typeof loadAgentChoices>) { return loadAgentChoices.call(this, ...args); }
  loadChatAgentChoices(...args: Parameters<typeof loadChatAgentChoices>) { return loadChatAgentChoices.call(this, ...args); }
  selectChatAgent(...args: Parameters<typeof selectChatAgent>) { return selectChatAgent.call(this, ...args); }
  refreshContext(...args: Parameters<typeof refreshContext>) { return refreshContext.call(this, ...args); }
  toggleFilesDrawer(...args: Parameters<typeof toggleFilesDrawer>) { return toggleFilesDrawer.call(this, ...args); }

  scratchExpanded = $state(readStoredScratchExpanded());

  showArchived = $state(false);

  sidebarSearch = $state('');

  hubEnabled = $state(false);

  primaryProjectId = $state<string>(DEFAULT_PROJECT_ID);

  projects = $state<ProjectInfo[]>([]);

  collapsedProjects = $state<Record<string, boolean>>({ [SCRATCH_PROJECT_ID]: !readStoredScratchExpanded() });

  projectModels = $state<Record<string, ModelChoice[]>>({});

  projectHealth = $state<Record<string, HealthResponse>>({});

  private extensionState = $state<ExtensionCommandsState>({ snapshots: {}, loading: false, error: null, busyKey: null });

  private readonly extensionCommands = new ExtensionCommands(this.extensionState, {
    foregroundProjectId: () => this.activeProjectId,
    isAuthBlocked: () => !this.connected && this.authRequired,
    requireAuth: () => { this.authRequired = true; },
    requestOptions: (id) => reqOptsFor(this, id),
    getHealth: (id) => this.projectHealth[id],
    setHealth: (id, health) => { this.projectHealth = { ...this.projectHealth, [id]: health }; },
    refreshCustomizations: (id) => loadActiveCustomizations(this, id, true),
    showToast: (text, tone) => this.showToast(text, tone),
  });

  get projectExtensions() { return this.extensionState.snapshots; }

  get extensionsLoading() { return this.extensionState.loading; }

  get extensionsError() { return this.extensionState.error; }

  get extensionsBusyKey() { return this.extensionState.busyKey; }

  get sidebarLayout() { return this[workbenchInternals].threadTriage.sidebarLayout; }

  set sidebarLayout(value: ThreadTriage['sidebarLayout']) { this[workbenchInternals].threadTriage.sidebarLayout = value; }

  get lifecycleNow() { return this[workbenchInternals].threadTriage.lifecycleNow; }

  set lifecycleNow(value: ThreadTriage['lifecycleNow']) { this[workbenchInternals].threadTriage.lifecycleNow = value; }

  get autoSettleDays() { return this[workbenchInternals].threadTriage.autoSettleDays; }

  set autoSettleDays(value: ThreadTriage['autoSettleDays']) { this[workbenchInternals].threadTriage.autoSettleDays = value; }

  get lifecycleUndo() { return this[workbenchInternals].threadTriage.lifecycleUndo; }

  set lifecycleUndo(value: ThreadTriage['lifecycleUndo']) { this[workbenchInternals].threadTriage.lifecycleUndo = value; }

  modelsLoading = $state(false);
  modelsError = $state<string | null>(null);

  get stageOpen() { return this[workbenchInternals].stage.stageOpen; }

  set stageOpen(value: CanvasStageState['stageOpen']) { this[workbenchInternals].stage.stageOpen = value; }

  get stageUserCollapsed() { return this[workbenchInternals].stage.stageUserCollapsed; }

  set stageUserCollapsed(value: CanvasStageState['stageUserCollapsed']) { this[workbenchInternals].stage.stageUserCollapsed = value; }

  get stageFocusedId() { return this[workbenchInternals].stage.stageFocusedId; }

  set stageFocusedId(value: CanvasStageState['stageFocusedId']) { this[workbenchInternals].stage.stageFocusedId = value; }

  get stageHighlightedId() { return this[workbenchInternals].stage.stageHighlightedId; }

  set stageHighlightedId(value: CanvasStageState['stageHighlightedId']) { this[workbenchInternals].stage.stageHighlightedId = value; }

  get stageMobileTab() { return this[workbenchInternals].stage.stageMobileTab; }

  set stageMobileTab(value: CanvasStageState['stageMobileTab']) { this[workbenchInternals].stage.stageMobileTab = value; }

  get stageSplitRatio() { return this[workbenchInternals].stage.stageSplitRatio; }

  set stageSplitRatio(value: CanvasStageState['stageSplitRatio']) { this[workbenchInternals].stage.stageSplitRatio = value; }

  get webLayout() { return this[workbenchInternals].stage.webLayout; }

  set webLayout(value: CanvasStageState['webLayout']) { this[workbenchInternals].stage.webLayout = value; }

  get defaultCanvasTemplate() { return this[workbenchInternals].stage.defaultCanvasTemplate; }

  set defaultCanvasTemplate(value: CanvasStageState['defaultCanvasTemplate']) { this[workbenchInternals].stage.defaultCanvasTemplate = value; }

  get followAgent() { return this[workbenchInternals].stage.followAgent; }

  set followAgent(value: CanvasStageState['followAgent']) { this[workbenchInternals].stage.followAgent = value; }

  get copilotOpen() { return this[workbenchInternals].stage.copilotOpen; }

  set copilotOpen(value: CanvasStageState['copilotOpen']) { this[workbenchInternals].stage.copilotOpen = value; }

  get canvasActivityByInstance() { return this[workbenchInternals].stage.canvasActivityByInstance; }

  private canvasTemplatesState = $state<CanvasTemplatesState>({ byProject: {}, loading: false });

  get projectCanvasTemplates() { return this.canvasTemplatesState.byProject; }

  get canvasTemplatesLoading() { return this.canvasTemplatesState.loading; }

  saveCanvasTemplateDialogOpen = $state(false);

  get pendingToolConfirmation() { return this[workbenchInternals].stage.confirmations.pending; }

  readonly customizations: CustomizationManager;

  constructor(opts?: WorkbenchStoreOptions) {
    this[workbenchInternals] = {
      chat: new ChatContextState(),
      connection: new ConnectionState(opts),
      registry: new ThreadRegistryState(),
      sessions: new ProjectSessionState(),
      notifications: new NotificationState(),
      threadTriage: new ThreadTriage({
        activeProjectId: () => this.activeProjectId,
        activeThreadId: () => this.activeThreadId,
        getProjectSessions: () => this.projectSessions,
        sidebarProjectIds: () => this.sidebarProjectIds,
        getThreadStatus: (projectId, threadId) => this.getThreadStatus(projectId, threadId),
        sessionSummary: (projectId, threadId) => this.sessionSummary(projectId, threadId),
        upsertProjectSession: (id, summary, options) => upsertProjectSession(this, id, summary, options),
        pendingCreate: (id, threadId) => this[workbenchInternals].sessions.pendingCreatePromises.get(threadKey(id, threadId)),
        hasLocalSession: (key) => this[workbenchInternals].sessions.pendingSessionCreates.has(key) || this[workbenchInternals].sessions.localFallbackSessions.has(key),
        requestOptions: (id) => reqOptsFor(this, id),
        requireAuth: () => { this.authRequired = true; },
        showToast: (text, tone) => this.showToast(text, tone),
        refreshSessions: (id) => this.refreshSessionsForProject(id),
        startNewThread: (id) => this.startNewThreadInProject(id),
        selectThread: (id, threadId) => this.selectThread(id, threadId),
        announce: (text) => this.announce(text),
      }),
      stage: new CanvasStageState({
        isForeground: (projectId, threadId) => projectId === this.activeProjectId && threadId === this.activeThreadId,
        isConnected: () => this.connected,
        activeThread: () => this.activeThread,
        ensureThread: (id, threadId) => this.ensureThread(id, threadId),
        requestOptions: (id) => reqOptsFor(this, id),
        resyncThreadSurfaces: (id, threadId) => this.resyncThreadSurfaces(id, threadId),
        refreshCanvasTemplates: () => this.refreshCanvasTemplates(),
        applyCanvasTemplate: (name, opts) => this.applyCanvasTemplate(name, opts),
        onConfirmationExpired: () => this.showToast('Tool confirmation expired. Trigger the action again.', 'warning'),
      }),
      canvasResync: new CanvasResync({
        requestOptions: (id) => reqOptsFor(this, id),
        getThread: (id, threadId) => this[workbenchInternals].registry.threadMap.get(threadKey(id, threadId)),
        ensureThread: (id, threadId) => this.ensureThread(id, threadId),
      }),
      canvas: new CanvasRuntimeHandle((m) => ({ draftSyncQueue: m.createDraftSyncQueue(this), commands: new m.CanvasCommands(this.canvasTemplatesState, {
        activeThread: () => this.activeThread,
        activeProjectId: () => this.activeProjectId,
        requestOptions: (id) => reqOptsFor(this, id),
        isForeground: (thread) => thread.projectId === this.activeProjectId && thread.id === this.activeThreadId,
        getThread: (id, threadId) => this[workbenchInternals].registry.threadMap.get(threadKey(id, threadId)),
        ensureThread: (id, threadId) => this.ensureThread(id, threadId),
        resyncThreadSurfaces: (id, threadId) => this.resyncThreadSurfaces(id, threadId),
        onCommit: (...args) => this[workbenchInternals].stage.handleCanvasCommit(...args),
        showToast: (message, tone) => this.showToast(message, tone),
        requireAuth: () => { this.authRequired = true; },
        selectCanvasPage: (id) => this[workbenchInternals].stage.selectCanvasPage(id),
        openStage: (id) => this[workbenchInternals].stage.openStage(id),
        offerUndo: (surface) => {
          this.undoDismiss = surface;
          scheduleUndoTimeout(this, 9500);
        },
        getUndo: () => this.undoDismiss,
        dismissUndo: () => this.dismissUndo(),
        announce: (text) => this.announce(text),
      }) }), { loader: opts?.canvasRuntimeLoader, onLoadError: () => this.showToast('Couldn’t load Canvas tools — check your connection and try again.', 'error') }),
      drafts: new DraftPersistence(opts?.draftDebounceMs),
      runCommands: new RunCommands({
        workerStopped: (id) => this.hubEnabled && this.projectHealth[id]?.workerStatus === 'stopped',
        wakeProject: (id) => this.connectProject(id, { wake: true }),
        projectHealth: (id) => this.projectHealth[id],
        syncThreadStatus: (id, threadId, status) => syncThreadStatus(this, id, threadId, status),
        invalidateThread: () => { this[workbenchInternals].registry.versionCounter++; },
        startProjectJournal: (id) => startMultiplexedStream(this, id),
        chatAgentFor: (id) => chatAgentFor(this, id),
        isScratch: (id) => id === SCRATCH_PROJECT_ID,
        requireAuth: () => { this.authRequired = true; },
        isForeground: (thread) => thread.projectId === this.activeProjectId && thread.id === this.activeThreadId,
        refreshSessions: (id) => this.refreshSessionsForProject(id),
        clientId: () => this[workbenchInternals].stage.presence.clientId,
      }),
    };
    this.customizations = new CustomizationManager({
      runCommand: async (raw) => {
        const cleaned = raw.trim();
        await handleSlashCommand(this, cleaned.startsWith('/') ? cleaned : `/${cleaned}`);
      },
      sendPrompt: async (text) => { await this.sendPrompt(text); },
      toast: (text, tone = 'info') => { this.showToast(text, tone); },
      onAuthRequired: () => { this.authRequired = true; },
      onThemesChanged: () => { this.applyThemeAttribute(); },
      onComponentsChanged: () => { syncActiveWebCapabilities(this, true); },
    });
    this.ensureThread(this.activeProjectId, this.activeThreadId);
  }

  get activeProject(): ProjectInfo | null { return getActiveProject.call(this); }

  get activeThread(): ThreadStore { return getActiveThread.call(this); }

  ensureThread(...args: Parameters<typeof ensureThread>) { return ensureThread.call(this, ...args); }

  get items(): TranscriptItem[] { return this.activeThread.items; }

  get surfacesById(): Record<string, SurfaceRecord> { return this.activeThread.surfacesById; }

  get canvasTiles(): SurfaceRecord[] { return this.activeThread.canvasTiles; }

  get canvasPages(): CanvasPage[] { return this.activeThread.canvasPages; }

  get activeCanvasPageId(): string { return this.activeThread.resolvedActiveCanvasPageId; }

  get activePageCanvasTiles(): SurfaceRecord[] { return this.activeThread.activePageCanvasTiles; }

  get canvasUnreadByPage(): Record<string, number> { return this.activeThread.canvasUnreadByPage; }

  get canvasLayout(): CanvasLayout { return this.activeThread.canvasLayout; }

  get canvasRev(): number { return this.activeThread.canvasRev; }

  get canvasUnreadCount(): number { return this.activeThread.canvasUnreadCount; }

  get canvasTemplates(): CanvasTemplateSummary[] { return this.projectCanvasTemplates[this.activeProjectId] ?? []; }

  get hasSaveableCanvasTiles(): boolean {
    return this.canvasTiles.some(
      (t) => t.ownerKind === 'model' && t.payload.kind === 'a2ui',
    );
  }

  get isRunning(): boolean { return this.activeThread.isRunning; }

  get runStartedAtMs(): number | null { return this.activeThread.runStartedAtMs; }

  get threadId(): string { return this.activeThreadId; }

  get activeSessionTitle(): string | null { return this.activeThread.title; }

  get workspaceName(): string {
    if (this.activeProject) return this.activeProject.name;
    return this.projectHealth[this.activeProjectId]?.workspaceName || 'Ara';
  }

  get workspaceDir(): string | null {
    if (this.activeProject) return this.activeProject.path;
    return this.projectHealth[this.activeProjectId]?.workspaceDir ?? null;
  }

  get agentName(): string | null { return this.projectHealth[this.activeProjectId]?.agentName ?? this.activeProject?.agent ?? null; }

  get gitBranch(): string | null {
    if (this.projectMode !== "code" || this.activeProject?.is_scratch) return null;
    if (this.activeThread.branch) return this.activeThread.branch;
    return (
      this.activeProject?.git_branch ??
      this.projectHealth[this.activeProjectId]?.gitBranch ??
      null
    );
  }

  get activeWorktreePath(): string | null { return this.activeThread.worktreePath; }

  get modelLabel(): string {
    return (
      this.activeThread.modelLabel ??
      this.projectHealth[this.activeProjectId]?.model ??
      'connecting…'
    );
  }

  get modelDisplayName(): string | null {
    if (this.activeThread.modelLabel) return this.activeThread.modelDisplayName;
    return this.projectHealth[this.activeProjectId]?.modelDisplayName ?? null;
  }

  get reasoningEffort(): ReasoningEffort | null {
    // A loaded thread can explicitly use Default (null), even if a sibling chose High.
    if (this.activeThread.modelLabel) return this.activeThread.reasoningEffort;
    return this.projectHealth[this.activeProjectId]?.reasoningEffort ?? null;
  }

  get contextWindow(): number | null {
    if (this.activeThread.modelLabel) return this.activeThread.contextWindow;
    return this.projectHealth[this.activeProjectId]?.contextWindow ?? null;
  }

  get permissionMode(): PermissionMode {
    return (
      this.activeThread.permissionMode ??
      this.projectHealth[this.activeProjectId]?.permissionMode ??
      'auto'
    );
  }

  get commands(): CommandSpec[] {
    const core = this.projectHealth[this.activeProjectId]?.commands ?? [];
    const web = this.customizations.listCommands();
    if (web.length === 0) return core;
    const seen = new Set(core.map((c) => c.name.toLowerCase()));
    return [...core, ...web.filter((c) => !seen.has(c.name.toLowerCase()))];
  }

  get plugins(): PluginSummary[] { return this.projectHealth[this.activeProjectId]?.plugins ?? []; }

  get pluginErrors(): PluginLoadError[] { return this.projectHealth[this.activeProjectId]?.pluginErrors ?? []; }

  get untrustedItems(): string[] { return this.projectHealth[this.activeProjectId]?.untrustedItems ?? this.customizations.untrusted; }

  get customThemes(): CustomThemeMeta[] { return this.customizations.themes; }

  get customizationStyles(): WebAssetMeta[] { return this.customizations.styles; }

  get customizationScripts(): WebAssetMeta[] { return this.customizations.scripts; }

  get customizationErrors(): Array<{ source: string; error: string }> { return this.customizations.errors; }

  get extensionsSnapshot(): ExtensionsSnapshot | null { return this.projectExtensions[this.activeProjectId] ?? null; }

  get statusChips(): StatusChip[] {
    const tChips = this.activeThread.statusChips;
    if (tChips.length > 0) return tChips;
    return this.projectHealth[this.activeProjectId]?.statusChips ?? [];
  }

  get sessions(): SessionSummary[] { return this.projectSessions[this.activeProjectId] ?? []; }

  get models(): ModelChoice[] { return this.projectModels[this.activeProjectId] ?? []; }

  get workspaceFiles(): string[] { return getWorkspaceFiles.call(this); }

  get pendingInterrupts(): InterruptPrompt[] { return this.activeThread.pendingInterrupts; }

  get pendingAskUser(): AskUserPrompt | null { return this.activeThread.pendingAskUser; }

  get activeQueue(): QueuedPrompt[] { return this.activeThread.queue; }

  get usage(): UsageTotals { return this.activeThread.usage; }

  get composerDraft(): string { return this.activeThread.composerDraft; }

  set composerDraft(val: string) {
    this.activeThread.composerDraft = val;
    this[workbenchInternals].drafts.scheduleDraftPersist(this.activeProjectId, this.activeThreadId, val);
  }

  flushDrafts(): void { this[workbenchInternals].drafts.flushDrafts(); }

  get runningThreads(): Array<{ projectId: string; threadId: string; title: string; projectName: string }> { return getRunningThreads.call(this); }

  get attentionThreads(): Array<{
    projectId: string;
    threadId: string;
    title: string;
    projectName: string;
    status: ThreadStatus;
  }> { return getAttentionThreads.call(this); }

  get totalAttentionCount(): number { return getTotalAttentionCount.call(this); }

  get totalRunningCount(): number { return getTotalRunningCount.call(this); }

  get drawerActivity(): DrawerActivity { return getDrawerActivity.call(this); }

  getThreadStatus(...args: Parameters<typeof getThreadStatus>) { return getThreadStatus.call(this, ...args); }
  syncDocumentTitle(...args: Parameters<typeof syncDocumentTitle>) { return syncDocumentTitle.call(this, ...args); }
  announce(...args: Parameters<typeof announce>) { return announce.call(this, ...args); }
  showToast(...args: Parameters<typeof showToast>) { return showToast.call(this, ...args); }
  pauseToastTimer(...args: Parameters<typeof pauseToastTimer>) { return pauseToastTimer.call(this, ...args); }
  resumeToastTimer(...args: Parameters<typeof resumeToastTimer>) { return resumeToastTimer.call(this, ...args); }
  dismissToast(...args: Parameters<typeof dismissToast>) { return dismissToast.call(this, ...args); }
  pauseUndoTimer(...args: Parameters<typeof pauseUndoTimer>) { return pauseUndoTimer.call(this, ...args); }
  resumeUndoTimer(...args: Parameters<typeof resumeUndoTimer>) { return resumeUndoTimer.call(this, ...args); }
  dismissUndo(...args: Parameters<typeof dismissUndo>) { return dismissUndo.call(this, ...args); }
  setTheme(...args: Parameters<typeof setTheme>) { return setTheme.call(this, ...args); }
  setPreset(...args: Parameters<typeof setPreset>) { return setPreset.call(this, ...args); }
  toggleSidebar(...args: Parameters<typeof toggleSidebar>) { return toggleSidebar.call(this, ...args); }
  toggleProjectExpanded(...args: Parameters<typeof toggleProjectExpanded>) { return toggleProjectExpanded.call(this, ...args); }
  applyThemeAttribute(...args: Parameters<typeof applyThemeAttribute>) { return applyThemeAttribute.call(this, ...args); }
  setAuthToken(...args: Parameters<typeof setAuthToken>) { return setAuthToken.call(this, ...args); }
  connect(...args: Parameters<typeof connect>) { return connect.call(this, ...args); }
  pollBackgroundProjectStatuses(...args: Parameters<typeof pollBackgroundProjectStatuses>) { return pollBackgroundProjectStatuses.call(this, ...args); }
  connectProject(...args: Parameters<typeof connectProject>) { return connectProject.call(this, ...args); }
  disconnect(...args: Parameters<typeof disconnect>) { return disconnect.call(this, ...args); }
  refreshProjects(...args: Parameters<typeof refreshProjects>) { return refreshProjects.call(this, ...args); }
  addProjectWorkspace(...args: Parameters<typeof addProjectWorkspace>) { return addProjectWorkspace.call(this, ...args); }
  removeProjectWorkspace(...args: Parameters<typeof removeProjectWorkspace>) { return removeProjectWorkspace.call(this, ...args); }
  browseFsDirs(...args: Parameters<typeof browseFsDirs>) { return browseFsDirs.call(this, ...args); }
  refreshSessions(...args: Parameters<typeof refreshSessions>) { return refreshSessions.call(this, ...args); }
  refreshSessionsForProject(...args: Parameters<typeof refreshSessionsForProject>) { return refreshSessionsForProject.call(this, ...args); }
  refreshModels(...args: Parameters<typeof refreshModels>) { return refreshModels.call(this, ...args); }
  refreshWorkspaceFiles(...args: Parameters<typeof refreshWorkspaceFiles>) { return refreshWorkspaceFiles.call(this, ...args); }
  hydrateThread(...args: Parameters<typeof hydrateThread>) { return hydrateThread.call(this, ...args); }
  selectThread(...args: Parameters<typeof selectThread>) { return selectThread.call(this, ...args); }
  startNewThreadInProject(...args: Parameters<typeof startNewThreadInProject>) { return startNewThreadInProject.call(this, ...args); }
  startQuickWork(...args: Parameters<typeof startQuickWork>) { return startQuickWork.call(this, ...args); }
  newSession(...args: Parameters<typeof newSession>) { return newSession.call(this, ...args); }
  openSession(...args: Parameters<typeof openSession>) { return openSession.call(this, ...args); }
  renameSession(...args: Parameters<typeof renameSession>) { return renameSession.call(this, ...args); }
  togglePinSession(...args: Parameters<typeof togglePinSession>) { return togglePinSession.call(this, ...args); }
  toggleArchiveSession(...args: Parameters<typeof toggleArchiveSession>) { return toggleArchiveSession.call(this, ...args); }

  get sidebarProjectIds(): string[] { return getSidebarProjectIds.call(this); }

  sessionSummary(...args: Parameters<typeof sessionSummary>) { return sessionSummary.call(this, ...args); }
  getThreadRunStartedAt(...args: Parameters<typeof getThreadRunStartedAt>) { return getThreadRunStartedAt.call(this, ...args); }

  setSidebarLayout(layout: SidebarLayout) { return this[workbenchInternals].threadTriage.setSidebarLayout(layout); }
  setAutoSettleDays(days: number | null) { return this[workbenchInternals].threadTriage.setAutoSettleDays(days); }
  startLifecycleClock() { return this[workbenchInternals].threadTriage.startLifecycleClock(); }
  runLifecycleUndo() { return this[workbenchInternals].threadTriage.runLifecycleUndo(); }
  settleThread(sessionId: string, projectId?: string) { return this[workbenchInternals].threadTriage.settleThread(sessionId, projectId); }
  unsettleThread(sessionId: string, projectId?: string) { return this[workbenchInternals].threadTriage.unsettleThread(sessionId, projectId); }
  snoozeThread(sessionId: string, until: string, projectId?: string, opts?: { quiet?: boolean }) { return this[workbenchInternals].threadTriage.snoozeThread(sessionId, until, projectId, opts); }
  wakeThread(sessionId: string, projectId?: string) { return this[workbenchInternals].threadTriage.wakeThread(sessionId, projectId); }
  markThreadUnread(sessionId: string, projectId?: string) { return this[workbenchInternals].threadTriage.markThreadUnread(sessionId, projectId); }
  markThreadVisited(sessionId: string, projectId?: string) { return this[workbenchInternals].threadTriage.markThreadVisited(sessionId, projectId); }
  syncActiveThreadVisit() { return this[workbenchInternals].threadTriage.syncActiveThreadVisit(); }

  removeSession(...args: Parameters<typeof removeSession>) { return removeSession.call(this, ...args); }
  forkActiveSession(...args: Parameters<typeof forkActiveSession>) { return forkActiveSession.call(this, ...args); }
  compactActiveThread(...args: Parameters<typeof compactActiveThread>) { return compactActiveThread.call(this, ...args); }
  exportActiveThread(...args: Parameters<typeof exportActiveThread>) { return exportActiveThread.call(this, ...args); }
  isolateActiveThreadWorktree(...args: Parameters<typeof isolateActiveThreadWorktree>) { return isolateActiveThreadWorktree.call(this, ...args); }
  selectModel(...args: Parameters<typeof selectModel>) { return selectModel.call(this, ...args); }
  selectReasoningEffort(...args: Parameters<typeof selectReasoningEffort>) { return selectReasoningEffort.call(this, ...args); }
  cycleReasoningEffort(...args: Parameters<typeof cycleReasoningEffort>) { return cycleReasoningEffort.call(this, ...args); }
  selectPermissionMode(...args: Parameters<typeof selectPermissionMode>) { return selectPermissionMode.call(this, ...args); }

  loadExtensionsSnapshot(projectId?: string) { return this.extensionCommands.loadSnapshot(projectId); }
  togglePluginEnabled(name: string, enabled: boolean, scope?: 'user' | 'workspace') { return this.extensionCommands.togglePlugin(name, enabled, scope); }
  toggleMcpServerEnabled(name: string, enabled: boolean, scope?: 'user' | 'workspace') { return this.extensionCommands.toggleMcpServer(name, enabled, scope); }
  connectMcp(name: string, reconnect?: boolean) { return this.extensionCommands.connectMcp(name, reconnect); }
  reconnectAllMcp() { return this.extensionCommands.reconnectAllMcp(); }
  trustActiveWorkspace(scope?: 'workspace' | 'mcp') { return this.extensionCommands.trustWorkspace(scope); }
  revokeActiveWorkspaceTrust() { return this.extensionCommands.revokeTrust(); }
  reloadServerPlugins() { return this.extensionCommands.reloadPlugins(); }

  sendPrompt(...args: Parameters<typeof sendPrompt>) { return sendPrompt.call(this, ...args); }
  editQueueItem(...args: Parameters<typeof editQueueItem>) { return editQueueItem.call(this, ...args); }
  removeQueueItem(...args: Parameters<typeof removeQueueItem>) { return removeQueueItem.call(this, ...args); }
  withdrawLastQueueItem(...args: Parameters<typeof withdrawLastQueueItem>) { return withdrawLastQueueItem.call(this, ...args); }
  cancelActiveRun(...args: Parameters<typeof cancelActiveRun>) { return cancelActiveRun.call(this, ...args); }
  resolveInterrupts(...args: Parameters<typeof resolveInterrupts>) { return resolveInterrupts.call(this, ...args); }
  submitAskUser(...args: Parameters<typeof submitAskUser>) { return submitAskUser.call(this, ...args); }

  openStage(focusInstanceId?: string | null) { return this[workbenchInternals].stage.openStage(focusInstanceId); }
  closeStage() { return this[workbenchInternals].stage.closeStage(); }
  toggleStage() { return this[workbenchInternals].stage.toggleStage(); }
  setStageMobileTab(tab: 'chat' | 'canvas') { return this[workbenchInternals].stage.setStageMobileTab(tab); }
  setStageSplitRatio(ratio: number, persist = true) { return this[workbenchInternals].stage.setStageSplitRatio(ratio, persist); }
  focusCanvasTile(instanceId: string | null) { return this[workbenchInternals].stage.focusCanvasTile(instanceId); }
  toggleFollowAgent() { return this[workbenchInternals].stage.toggleFollowAgent(); }
  toggleCopilot() { return this[workbenchInternals].stage.toggleCopilot(); }
  toggleWebLayout(opts?: { compactViewport?: boolean }) { return this[workbenchInternals].stage.toggleWebLayout(opts); }
  ensureDefaultCanvasApplied() { return this[workbenchInternals].stage.ensureDefaultCanvasApplied(); }
  highlightCanvasTile(instanceId: string) { return this[workbenchInternals].stage.highlightCanvasTile(instanceId); }
  jumpToCanvasTile(instanceId: string) { return this[workbenchInternals].stage.jumpToCanvasTile(instanceId); }
  selectCanvasPage(pageId: string) { return this[workbenchInternals].stage.selectCanvasPage(pageId); }
  resyncThreadSurfaces(...args: Parameters<CanvasResync['resyncThreadSurfaces']>) { return this[workbenchInternals].canvasResync.resyncThreadSurfaces(...args); }
  createCanvasPage(...args: Parameters<CanvasCommands['createCanvasPage']>) { return runCanvasCommand(this, (c) => c.createCanvasPage(...args)); }
  renameCanvasPage(...args: Parameters<CanvasCommands['renameCanvasPage']>) { return runCanvasCommand(this, (c) => c.renameCanvasPage(...args)); }
  reorderCanvasPages(...args: Parameters<CanvasCommands['reorderCanvasPages']>) { return runCanvasCommand(this, (c) => c.reorderCanvasPages(...args)); }
  removeCanvasPage(...args: Parameters<CanvasCommands['removeCanvasPage']>) { return runCanvasCommand(this, (c) => c.removeCanvasPage(...args)); }
  moveCanvasTileToPage(...args: Parameters<CanvasCommands['moveCanvasTileToPage']>) { return runCanvasCommand(this, (c) => c.moveCanvasTileToPage(...args)); }
  promoteSurface(...args: Parameters<CanvasCommands['promoteSurface']>) { return runCanvasCommand(this, (c) => c.promoteSurface(...args)); }
  arrangeCanvas(...args: Parameters<CanvasCommands['arrangeCanvas']>) { return runCanvasCommand(this, (c) => c.arrangeCanvas(...args)); }
  resetCanvasLayout(...args: Parameters<CanvasCommands['resetCanvasLayout']>) { return runCanvasCommand(this, (c) => c.resetCanvasLayout(...args)); }
  refreshCanvasTemplates(...args: Parameters<CanvasCommands['refreshCanvasTemplates']>) { return runCanvasCommand(this, (c) => c.refreshCanvasTemplates(...args)); }
  applyCanvasTemplate(...args: Parameters<CanvasCommands['applyCanvasTemplate']>) { return runCanvasCommand(this, (c) => c.applyCanvasTemplate(...args)); }
  saveCanvasTemplate(...args: Parameters<CanvasCommands['saveCanvasTemplate']>) { return runCanvasCommand(this, (c) => c.saveCanvasTemplate(...args)).then(Boolean); }
  deleteSavedCanvasTemplate(...args: Parameters<CanvasCommands['deleteSavedCanvasTemplate']>) { return runCanvasCommand(this, (c) => c.deleteSavedCanvasTemplate(...args)); }
  dismissSurface(...args: Parameters<CanvasCommands['dismissSurface']>) { return runCanvasCommand(this, (c) => c.dismissSurface(...args)); }
  restoreDismissedSurface(...args: Parameters<CanvasCommands['restoreDismissedSurface']>) { return runCanvasCommand(this, (c) => c.restoreDismissedSurface(...args)); }

  updateManagedSurfaceDataModel(...args: Parameters<typeof updateManagedSurfaceDataModel>) { return updateManagedSurfaceDataModel.call(this, ...args); }
  confirmPendingToolAction(...args: Parameters<typeof confirmPendingToolAction>) { return this[workbenchInternals].canvas.run((rt) => rt.module.confirmPendingToolAction.call(this, ...args)); }
  cancelPendingToolAction(...args: Parameters<typeof cancelPendingToolAction>) { return cancelPendingToolAction.call(this, ...args); }
  triggerSurfaceAction(...args: Parameters<typeof triggerSurfaceAction>) { return runSurfaceAction(this, ...args); }
  updateA2UIDataModel(...args: Parameters<typeof updateA2UIDataModel>) { return updateA2UIDataModel.call(this, ...args); }
  triggerA2UIAction(actionMsg: Parameters<typeof triggerA2UIAction>[0]) { return runSurfaceAction(this, null, actionMsg); }
}
