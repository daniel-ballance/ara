import {
  HttpStatusError,
  UnauthorizedError,
  ThreadRunRequestError,
  addProject,
  applyThreadCanvasTemplate,
  approveWorkspaceTrust,
  arrangeThreadSurfaces,
  browseDirectories,
  cancelThreadRun,
  compactThread,
  connectMcpServer,
  createSession,
  createThreadCanvasPage,
  createThreadWorktree,
  deleteCanvasTemplate,
  deleteProject,
  deleteSession,
  deleteThreadQueueItem,
  dismissThreadSurface,
  dispatchA2UIAction,
  enqueueThreadPrompt,
  exportThreadBlob,
  fetchCanvasTemplates,
  fetchExtensions,
  fetchHealth,
  fetchAgents, fetchContext, patchContextInstructions, wakeProject,
  fetchModels,
  fetchProjects,
  fetchSessions,
  fetchThreadSnapshot,
  fetchThreadSurfaces,
  fetchWorkspaceFiles,
  forkSession,
  moveThreadSurfaceToPage,
  patchSession,
  patchThreadQueueItem,
  patchThreadSurfaceData,
  postCanvasPresence,
  promoteThreadSurface,
  reconnectAllMcpServers,
  reloadPlugins,
  removeThreadCanvasPage,
  renameThreadCanvasPage,
  reorderThreadCanvasPages,
  resetThreadSurfacesLayout,
  restoreThreadSurface,
  revokeWorkspaceTrust,
  setMcpServerEnabled,
  setPermissionMode,
  setPluginEnabled,
  setReasoningEffort,
  saveThreadCanvasTemplate,
  startThreadRun,
  streamAguiRun,
  streamCommand,
  streamMultiplexedThreadEvents,
  submitAskUserAnswer,
  switchModel,
  triggerThreadSurfaceAction,
  type AGUIRequestOptions,
  type ExtensionsMutationResponse,
} from '../agui';
import * as clientPerf from '../client-perf';
import { CustomizationManager } from '../customizations.svelte';
import {
  DraftSyncQueue,
  diffDataModelPaths,
  parseWebLayoutOverrides,
  type CanvasActivityEntry,
  type PendingToolConfirmation,
} from './canvasCoDrive';
import { formatEffortLabel, formatPermissionMode, formatPrettyModel } from '../format';
import {
  DEFAULT_AUTO_SETTLE_DAYS,
  DEFAULT_SIDEBAR_LAYOUT,
  type DrawerActivity,
  type SidebarLayout,
  buildSidebarModel,
  hasUnseenCompletion,
  inboxOrder,
  nextLifecycleDeadline,
  nextThreadKey,
  summarizeDrawerActivity,
  wokeAt,
} from '../threadLifecycle';
import type {
  AGUIEvent,
  AddProjectInput, AgentChoice, ContextSnapshot, ProjectMode,
  AskUserPrompt,
  CanvasCommitValue,
  CanvasLayout,
  CanvasPage,
  CanvasTemplateSummary,
  CommandSpec,
  CustomThemeMeta,
  DirectoryListing,
  ExtensionsSnapshot,
  HealthResponse,
  InterruptDecision,
  InterruptPrompt,
  ModelChoice,
  PermissionMode,
  PluginLoadError,
  PluginSummary,
  PresetChoice,
  ProjectInfo,
  QueuedPrompt,
  ReasoningEffort,
  SaveCanvasTemplateInput,
  SessionSummary,
  StatusChip,
  SurfaceRecord,
  ThemeChoice,
  ThreadStatus,
  TileSize,
  TranscriptItem,
  UsageTotals,
  UserAttachmentPreview,
  UserContentPart,
  WebAssetMeta,
} from '../types';
import { updateCanvasDraft, defaultMakeId as makeId } from './reducer';
import { ThreadStore } from './thread.svelte';

export type { PresetChoice, ThemeChoice };

export const SCRATCH_PROJECT_ID = 'scratch';
const DEFAULT_PROJECT_ID = 'default';
const JOURNAL_BOOKKEEPING = new Set([
  'ara.user.submitted', 'ara.thread.status', 'ara.queue.updated', 'ara.steer.delivered',
]);

const TOKEN_STORAGE_KEY = 'ara.web.authToken';
const TOKEN_REMEMBER_KEY = 'ara.web.rememberAuthToken';
const THEME_STORAGE_KEY = 'ara.web.theme';
const PRESET_STORAGE_KEY = 'ara.web.preset';
const CUSTOM_SEEDS_STORAGE_KEY = 'ara.web.customThemeSeeds';
const SIDEBAR_STORAGE_KEY = 'ara.web.sidebarCollapsed';
const SCRATCH_EXPANDED_KEY = 'ara.web.scratchExpanded';
const AUTO_SETTLE_STORAGE_KEY = 'ara.web.autoSettleDays';
const SIDEBAR_LAYOUT_STORAGE_KEY = 'ara.web.sidebarLayout';
const LIFECYCLE_UNDO_MS = 5000;
const STAGE_SPLIT_STORAGE_KEY = 'ara.web.stageSplitRatio';
const LAST_ROUTE_STORAGE_KEY = 'ara.web.lastRoute';
const DRAFTS_STORAGE_KEY = 'ara.web.drafts';
const MAX_PERSISTED_DRAFTS = 24;
const MAX_DRAFT_CHARS = 16_384;
const DRAFT_SAVE_DEBOUNCE_MS = 250;
const PRESET_SLUG_RE = /^[a-z0-9][a-z0-9-]{0,47}$/;

export type ConnectionStatus = 'connected' | 'reconnecting' | 'offline';

export interface WorkbenchStoreOptions {
  requestTimeoutMs?: number;
  streamOpenTimeoutMs?: number;
  streamStallTimeoutMs?: number;
  initialBackoffMs?: number;
  draftDebounceMs?: number;
}

function isBrowserOffline(): boolean {
  return typeof navigator !== 'undefined' && navigator.onLine === false;
}

function isPageVisible(): boolean {
  return typeof document === 'undefined' || document.visibilityState !== 'hidden';
}

function abortableDelay(ms: number, signal: AbortSignal): Promise<void> {
  if (signal.aborted) return Promise.resolve();
  return new Promise((resolve) => {
    const onAbort = () => {
      clearTimeout(timer);
      resolve();
    };
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    signal.addEventListener('abort', onAbort, { once: true });
  });
}

function readPersistedLastRoute(): { projectId: string; threadId: string } | null {
  try {
    const raw = localStorage.getItem(LAST_ROUTE_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as { projectId?: unknown; threadId?: unknown };
    if (
      typeof parsed?.projectId === 'string' &&
      parsed.projectId.trim() &&
      typeof parsed?.threadId === 'string' &&
      parsed.threadId.trim()
    ) {
      return { projectId: parsed.projectId, threadId: parsed.threadId };
    }
  } catch {
    // ignore storage errors
  }
  return null;
}

function persistLastRoute(projectId: string, threadId: string): void {
  if (!projectId || !threadId) return;
  try {
    localStorage.setItem(
      LAST_ROUTE_STORAGE_KEY,
      JSON.stringify({ projectId, threadId, updatedAt: Date.now() }),
    );
  } catch {
    // ignore storage errors
  }
}

type DraftMap = Record<string, { text: string; updatedAt: number }>;

function readDraftMap(): DraftMap {
  try {
    const raw = localStorage.getItem(DRAFTS_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    if (!parsed || typeof parsed !== 'object') return {};
    const out: DraftMap = {};
    for (const [key, entry] of Object.entries(parsed)) {
      if (typeof entry === 'string') {
        if (entry) out[key] = { text: entry.slice(0, MAX_DRAFT_CHARS), updatedAt: 0 };
      } else if (entry && typeof entry === 'object') {
        const rec = entry as { text?: unknown; updatedAt?: unknown };
        if (typeof rec.text === 'string' && rec.text) {
          out[key] = {
            text: rec.text.slice(0, MAX_DRAFT_CHARS),
            updatedAt: typeof rec.updatedAt === 'number' && Number.isFinite(rec.updatedAt) ? rec.updatedAt : 0,
          };
        }
      }
    }
    return out;
  } catch {
    return {};
  }
}

function writeDraftMap(map: DraftMap): void {
  try {
    const entries = Object.entries(map)
      .filter(([, v]) => Boolean(v.text))
      .sort((a, b) => b[1].updatedAt - a[1].updatedAt)
      .slice(0, MAX_PERSISTED_DRAFTS);
    if (entries.length === 0) {
      localStorage.removeItem(DRAFTS_STORAGE_KEY);
      return;
    }
    const bounded: DraftMap = {};
    for (const [k, v] of entries) {
      bounded[k] = { text: v.text.slice(0, MAX_DRAFT_CHARS), updatedAt: v.updatedAt };
    }
    localStorage.setItem(DRAFTS_STORAGE_KEY, JSON.stringify(bounded));
  } catch {
    // ignore storage quota errors
  }
}

function readPersistedDraft(projectId: string, threadId: string): string {
  const map = readDraftMap();
  return map[threadKey(projectId, threadId)]?.text ?? '';
}

function readStoredStageSplitRatio(): number {
  try {
    const val = Number(localStorage.getItem(STAGE_SPLIT_STORAGE_KEY));
    if (Number.isFinite(val) && val >= 0.32 && val <= 0.72) return val;
  } catch {
    // ignore
  }
  return 0.56;
}

const EFFORT_CYCLE: Array<ReasoningEffort | null> = [
  null,
  'none',
  'low',
  'medium',
  'high',
  'xhigh',
  'max',
];

/** Opt-in "remember on this device": iOS clears sessionStorage whenever an installed PWA is killed. */
function readRememberToken(): boolean {
  try {
    return localStorage.getItem(TOKEN_REMEMBER_KEY) === '1';
  } catch {
    return false;
  }
}

function readStoredToken(): string {
  try {
    const session = sessionStorage.getItem(TOKEN_STORAGE_KEY);
    if (session) return session;
  } catch {
    // fall through to the remembered copy
  }
  if (!readRememberToken()) return '';
  try {
    return localStorage.getItem(TOKEN_STORAGE_KEY) ?? '';
  } catch {
    return '';
  }
}

function readStoredTheme(): ThemeChoice {
  try {
    const val = localStorage.getItem(THEME_STORAGE_KEY);
    if (val === 'light' || val === 'dark' || val === 'system') return val;
  } catch {
    // ignore
  }
  return 'system';
}

function readStoredPreset(): PresetChoice {
  try {
    const val = localStorage.getItem(PRESET_STORAGE_KEY);
    if (val && PRESET_SLUG_RE.test(val)) return val;
  } catch {
    // ignore
  }
  return 't3-slate';
}

function readStoredSidebarCollapsed(): boolean {
  try {
    return localStorage.getItem(SIDEBAR_STORAGE_KEY) === 'true';
  } catch {
    return false;
  }
}

function readStoredSidebarLayout(): SidebarLayout {
  try {
    const raw = localStorage.getItem(SIDEBAR_LAYOUT_STORAGE_KEY);
    return raw === 'inbox' || raw === 'folders' ? raw : DEFAULT_SIDEBAR_LAYOUT;
  } catch {
    return DEFAULT_SIDEBAR_LAYOUT;
  }
}

function readStoredAutoSettleDays(): number | null {
  try {
    const raw = localStorage.getItem(AUTO_SETTLE_STORAGE_KEY);
    if (raw === 'off') return null;
    const val = Number(raw);
    return raw !== null && Number.isFinite(val) && val > 0 ? val : DEFAULT_AUTO_SETTLE_DAYS;
  } catch {
    return DEFAULT_AUTO_SETTLE_DAYS;
  }
}

function readStoredScratchExpanded(): boolean {
  try {
    return localStorage.getItem(SCRATCH_EXPANDED_KEY) === 'true';
  } catch {
    return false;
  }
}

interface ProjectState {
  health: HealthResponse | null;
  runtimeId: string | null;
  sessions: SessionSummary[];
  models: ModelChoice[];
  files: string[];
  lastSeq: number;
  connected: boolean;
  loading: boolean;
  streamAbort: AbortController | null;
}

function threadKey(projectId: string, threadId: string): string {
  return `${projectId}:${threadId}`;
}

export class WorkbenchStore {
  // ── Connection & preferences ──────────────────────────────────────────
  connected = $state(false);
  connectionStatus = $state<ConnectionStatus>(isBrowserOffline() ? 'offline' : 'reconnecting');
  authRequired = $state(false);
  connectionError = $state<string | null>(null);
  authToken = $state(readStoredToken());
  rememberAuthToken = $state(readRememberToken());
  theme = $state<ThemeChoice>(readStoredTheme());
  preset = $state<PresetChoice>(readStoredPreset());
  sidebarCollapsed = $state(readStoredSidebarCollapsed());
  contextDrawerOpen = $state(false);
  contextSnapshot = $state<ContextSnapshot | null>(null);
  contextError = $state<string | null>(null);
  contextLoading = $state(false);
  private contextRequest = 0;
  private contextSnapshotKey = "";
  chatAgentChoices = $state<AgentChoice[]>([]);
  private lastChatAgent = $state(
    typeof window === 'undefined' ? 'py' : window.localStorage?.getItem('ara.web.lastChatAgent') || 'py',
  );
  private chatAgentOverrides = $state<Record<string, string>>({});

  get projectMode(): ProjectMode {
    return this.activeProject?.mode ?? this.projectHealth[this.activeProjectId]?.projectMode ??
      (this.activeProjectId === SCRATCH_PROJECT_ID ? 'chat' : 'code');
  }

  get chatAgent(): string {
    return this.chatAgentFor(this.activeThreadId);
  }

  private chatAgentFor(threadId: string): string {
    const summary = (this.projectSessions[SCRATCH_PROJECT_ID] ?? []).find((session) => session.session_id === threadId);
    if (summary?.message_count && summary.agent_name) return summary.agent_name;
    return this.chatAgentOverrides[threadId] ?? summary?.agent_name ?? this.lastChatAgent;
  }

  get contextRequestOptions(): AGUIRequestOptions { return this.reqOpts; }

  get contextThreadId(): string | undefined {
    return this.activeProjectId === SCRATCH_PROJECT_ID ? this.activeThreadId : undefined;
  }

  get contextKey(): string {
    return threadKey(this.activeProjectId, this.contextThreadId ?? '');
  }

  async loadAgentChoices(path?: string): Promise<AgentChoice[]> {
    return fetchAgents({ baseUrl: '', token: this.authToken || null }, path);
  }

  async loadChatAgentChoices(): Promise<void> {
    try {
      this.chatAgentChoices = await fetchAgents(this.reqOptsFor(SCRATCH_PROJECT_ID));
    } catch (err) {
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  selectChatAgent(agent: string) {
    this.chatAgentOverrides = { ...this.chatAgentOverrides, [this.activeThreadId]: agent };
    this.lastChatAgent = agent;
    if (typeof window !== 'undefined') window.localStorage?.setItem('ara.web.lastChatAgent', agent);
    const threadId = this.activeThreadId;
    const projectId = this.activeProjectId;
    const key = threadKey(projectId, threadId);
    const previousCreate = this.pendingCreatePromises.get(key) ?? Promise.resolve();
    void previousCreate.then(async () => {
      if (this.chatAgentOverrides[threadId] !== agent) return;
      try {
        const summary = await createSession(this.reqOptsFor(projectId), { sessionId: threadId, agent });
        if (summary && this.chatAgentOverrides[threadId] === agent) this.upsertProjectSession(projectId, summary);
      } catch (err) {
        this.showToast(err instanceof Error ? err.message : String(err), 'error');
      }
    });
  }

  async refreshContext(reset = false): Promise<void> {
    if (this.projectMode !== 'chat') return;
    const request = ++this.contextRequest;
    const scope = this.contextKey;
    this.contextLoading = true;
    if (reset || scope !== this.contextSnapshotKey) this.contextSnapshot = null;
    this.contextSnapshotKey = scope;
    this.contextError = null;
    try {
      const data = await fetchContext(this.reqOpts, this.contextThreadId);
      if (request === this.contextRequest && scope === this.contextKey) this.contextSnapshot = data;
    } catch (err) {
      if (request === this.contextRequest) this.contextError = err instanceof Error ? err.message : String(err);
    } finally {
      if (request === this.contextRequest) this.contextLoading = false;
    }
  }

  toggleFilesDrawer() {
    this.contextDrawerOpen = false;
    this.filesDrawerOpen = !this.filesDrawerOpen;
  }

  scratchExpanded = $state(readStoredScratchExpanded());
  showArchived = $state(false);
  sidebarSearch = $state('');
  filesDrawerOpen = $state(false);
  liveAnnouncement = $state('');
  toast = $state<{ id: number; text: string; tone: 'info' | 'warning' | 'error' } | null>(null);

  // ── Multi-project & multi-thread workbench state ──────────────────────
  hubEnabled = $state(false);
  primaryProjectId = $state<string>(DEFAULT_PROJECT_ID);
  projects = $state<ProjectInfo[]>([]);
  activeProjectId = $state<string>(DEFAULT_PROJECT_ID);
  activeThreadId = $state<string>(makeId('thread'));
  collapsedProjects = $state<Record<string, boolean>>({ [SCRATCH_PROJECT_ID]: !readStoredScratchExpanded() });

  // Reactive maps (replaced/updated cleanly for Svelte 5 fine-grained reactivity)
  projectSessions = $state<Record<string, SessionSummary[]>>({});
  projectModels = $state<Record<string, ModelChoice[]>>({});
  projectFiles = $state<Record<string, string[]>>({});
  projectHealth = $state<Record<string, HealthResponse>>({});
  projectExtensions = $state<Record<string, ExtensionsSnapshot>>({});
  extensionsLoading = $state(false);
  extensionsError = $state<string | null>(null);
  extensionsBusyKey = $state<string | null>(null);
  threadStatusMap = $state<Record<string, ThreadStatus>>({});
  /** When each working thread's run began (server time when known, else when we saw it start). */
  threadRunStartedMap = $state<Record<string, string>>({});
  /** Threads idle for this many days settle on their own (`null` = never). */
  autoSettleDays = $state<number | null>(readStoredAutoSettleDays());
  /** One inbox across projects, or a folder per project. */
  sidebarLayout = $state<SidebarLayout>(readStoredSidebarLayout());
  /** Clock the sidebar's lifecycle rules read; ticks every minute and when a snooze ends. */
  lifecycleNow = $state(Date.now());
  /** The last settle/snooze, offered as Undo in the sidebar for a few seconds. */
  lifecycleUndo = $state<{ id: number; label: string; run: () => void } | null>(null);
  private lifecycleUndoSeq = 0;
  private lifecycleUndoTimer: ReturnType<typeof setTimeout> | null = null;
  private lifecycleClockTimer: ReturnType<typeof setTimeout> | null = null;
  private visitInFlight = new Set<string>();
  /** A thread the user marked unread while it was open: do not re-mark it visited until they leave. */
  private keepUnreadKey: string | null = null;
  modelsLoading = $state(false);
  sessionsLoading = $state(false);

  // Per-thread store registry
  private threadMap = new Map<string, ThreadStore>();
  private projectInternal = new Map<string, ProjectState>();
  private pendingRunStarts = new Map<string, boolean>();
  private fallbackRunAborts = new Map<string, AbortController>();
  // Dynamic Canvas UI state (client-owned visibility, split ratio, focus & undo)
  stageOpen = $state(false);
  stageUserCollapsed = $state(false);
  stageFocusedId = $state<string | null>(null);
  stageHighlightedId = $state<string | null>(null);
  stageMobileTab = $state<'chat' | 'canvas'>('chat');
  stageSplitRatio = $state<number>(readStoredStageSplitRatio());
  projectCanvasTemplates = $state<Record<string, CanvasTemplateSummary[]>>({});
  canvasTemplatesLoading = $state(false);
  saveCanvasTemplateDialogOpen = $state(false);
  undoDismiss = $state<{
    projectId: string;
    threadId: string;
    instanceId: string;
    title: string;
    undoToken: string;
  } | null>(null);
  private undoTimer: number | null = null;
  private highlightTimer: number | null = null;
  // Canvas co-driving & Canvas-first App Shell state
  webLayout = $state<'chat-first' | 'canvas-first'>('chat-first');
  defaultCanvasTemplate = $state<string | null>(null);
  followAgent = $state(true);
  copilotOpen = $state(true);
  canvasActivityByInstance = $state<Record<string, CanvasActivityEntry>>({});
  pendingToolConfirmation = $state<PendingToolConfirmation | null>(null);
  private webLayoutUserSet = false;
  private canvasActivityTimers = new Map<string, number>();
  private draftSyncQueue = new DraftSyncQueue(
    async (projectId, threadId, instanceId, patch) => {
      await patchThreadSurfaceData(this.reqOptsFor(projectId), threadId, instanceId, patch);
    },
    400,
  );

  private pendingSessionCreates = new Map<string, SessionSummary>();
  private pendingCreatePromises = new Map<string, Promise<void>>();
  private localFallbackSessions = new Map<string, SessionSummary>();
  private toastTimer: number | null = null;
  private toastSeq = 0;
  private toastDeadlineMs = 0;
  private toastRemainingMs = 0;
  private undoDeadlineMs = 0;
  private undoRemainingMs = 0;
  private hashListener: (() => void) | null = null;
  private beforeUnloadListener: ((e: BeforeUnloadEvent) => void) | null = null;
  private visibilityListener: (() => void) | null = null;
  private pageShowListener: ((e: PageTransitionEvent) => void) | null = null;
  private pageHideListener: (() => void) | null = null;
  private onlineListener: (() => void) | null = null;
  private offlineListener: (() => void) | null = null;
  private colorSchemeMedia: MediaQueryList | null = null;
  private colorSchemeListener: (() => void) | null = null;
  private hasConnectedOnce = false;
  private connectInFlight: Promise<boolean> | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private reconnectBackoffMs: number;
  private hydrationRetryTimer: ReturnType<typeof setTimeout> | null = null;
  private pausedForBackground = false;
  private backgroundStatusTimer: ReturnType<typeof setTimeout> | null = null;
  private activeStreamProjectId: string | null = null;
  private pendingDraftWrites = new Map<string, string>();
  private draftSaveTimer: ReturnType<typeof setTimeout> | null = null;
  private readonly requestTimeoutMs: number;
  private readonly streamOpenTimeoutMs: number;
  private readonly streamStallTimeoutMs: number;
  private readonly initialBackoffMs: number;
  private readonly initialConnectBackoffMs: number;
  private readonly draftDebounceMs: number;
  private versionCounter = $state(0);

  readonly customizations: CustomizationManager;

  constructor(opts?: WorkbenchStoreOptions) {
    this.requestTimeoutMs = opts?.requestTimeoutMs ?? 10_000;
    this.streamOpenTimeoutMs = opts?.streamOpenTimeoutMs ?? 8_000;
    this.streamStallTimeoutMs = opts?.streamStallTimeoutMs ?? 45_000;
    this.initialBackoffMs = opts?.initialBackoffMs ?? 800;
    this.initialConnectBackoffMs = opts?.initialBackoffMs ?? 1500;
    this.reconnectBackoffMs = this.initialConnectBackoffMs;
    this.draftDebounceMs = opts?.draftDebounceMs ?? DRAFT_SAVE_DEBOUNCE_MS;
    this.customizations = new CustomizationManager({
      runCommand: async (raw) => {
        const cleaned = raw.trim();
        await this.handleSlashCommand(cleaned.startsWith('/') ? cleaned : `/${cleaned}`);
      },
      sendPrompt: async (text) => {
        await this.sendPrompt(text);
      },
      toast: (text, tone = 'info') => {
        this.showToast(text, tone);
      },
      onAuthRequired: () => {
        this.authRequired = true;
      },
      onThemesChanged: () => {
        this.applyThemeAttribute();
      },
    });
    this.ensureThread(this.activeProjectId, this.activeThreadId);
  }

  // ── Active project & thread helpers ───────────────────────────────────

  get activeProject(): ProjectInfo | null {
    return this.projects.find((p) => p.id === this.activeProjectId) ?? null;
  }

  get activeThread(): ThreadStore {
    void this.versionCounter;
    return this.ensureThread(this.activeProjectId, this.activeThreadId);
  }

  ensureThread(projectId: string, threadId: string): ThreadStore {
    const key = threadKey(projectId, threadId);
    let ts = this.threadMap.get(key);
    if (!ts) {
      ts = new ThreadStore(projectId, threadId);
      const savedDraft = this.pendingDraftWrites.has(key)
        ? (this.pendingDraftWrites.get(key) ?? '')
        : readPersistedDraft(projectId, threadId);
      if (savedDraft) {
        ts.composerDraft = savedDraft;
      }
      const health = this.projectHealth[projectId];
      if (health) {
        ts.modelLabel = health.model;
        ts.modelDisplayName = health.modelDisplayName ?? null;
        ts.reasoningEffort = health.reasoningEffort ?? null;
        ts.contextWindow = health.contextWindow;
        ts.permissionMode = health.permissionMode;
        ts.statusChips = health.statusChips ?? [];
      }
      this.threadMap.set(key, ts);
    }
    return ts;
  }

  private reqOptsFor(projectId: string): AGUIRequestOptions {
    const proj = this.projects.find((p) => p.id === projectId);
    const baseUrl =
      this.hubEnabled && proj && !proj.is_primary ? proj.baseUrl : '';
    return { baseUrl, token: this.authToken || null };
  }

  private get reqOpts(): AGUIRequestOptions {
    return this.reqOptsFor(this.activeProjectId);
  }

  private getProjectInternal(projectId: string): ProjectState {
    let st = this.projectInternal.get(projectId);
    if (!st) {
      st = {
        health: null,
        runtimeId: null,
        sessions: [],
        models: [],
        files: [],
        lastSeq: 0,
        connected: false,
        loading: false,
        streamAbort: null,
      };
      this.projectInternal.set(projectId, st);
    }
    return st;
  }

  // ── Backward-compatible active-thread accessors for components ────────

  get items(): TranscriptItem[] {
    return this.activeThread.items;
  }

  get surfacesById(): Record<string, SurfaceRecord> {
    return this.activeThread.surfacesById;
  }

  get canvasTiles(): SurfaceRecord[] {
    return this.activeThread.canvasTiles;
  }

  get canvasPages(): CanvasPage[] {
    return this.activeThread.canvasPages;
  }

  get activeCanvasPageId(): string {
    return this.activeThread.resolvedActiveCanvasPageId;
  }

  get activePageCanvasTiles(): SurfaceRecord[] {
    return this.activeThread.activePageCanvasTiles;
  }

  get canvasUnreadByPage(): Record<string, number> {
    return this.activeThread.canvasUnreadByPage;
  }

  get canvasLayout(): CanvasLayout {
    return this.activeThread.canvasLayout;
  }

  get canvasRev(): number {
    return this.activeThread.canvasRev;
  }

  get canvasUnreadCount(): number {
    return this.activeThread.canvasUnreadCount;
  }

  get canvasTemplates(): CanvasTemplateSummary[] {
    return this.projectCanvasTemplates[this.activeProjectId] ?? [];
  }

  get hasSaveableCanvasTiles(): boolean {
    return this.canvasTiles.some(
      (t) => t.ownerKind === 'model' && t.payload.kind === 'a2ui',
    );
  }

  get isRunning(): boolean {
    return this.activeThread.isRunning;
  }

  get runStartedAtMs(): number | null {
    return this.activeThread.runStartedAtMs;
  }

  get threadId(): string {
    return this.activeThreadId;
  }

  get activeSessionTitle(): string | null {
    return this.activeThread.title;
  }

  get workspaceName(): string {
    if (this.activeProject) return this.activeProject.name;
    return this.projectHealth[this.activeProjectId]?.workspaceName || 'Ara';
  }

  get workspaceDir(): string | null {
    if (this.activeProject) return this.activeProject.path;
    return this.projectHealth[this.activeProjectId]?.workspaceDir ?? null;
  }

  get agentName(): string | null {
    return this.projectHealth[this.activeProjectId]?.agentName ?? this.activeProject?.agent ?? null;
  }

  get gitBranch(): string | null {
    if (this.projectMode !== "code" || this.activeProject?.is_scratch) return null;
    if (this.activeThread.branch) return this.activeThread.branch;
    return (
      this.activeProject?.git_branch ??
      this.projectHealth[this.activeProjectId]?.gitBranch ??
      null
    );
  }

  get activeWorktreePath(): string | null {
    return this.activeThread.worktreePath;
  }

  get modelLabel(): string {
    return (
      this.activeThread.modelLabel ??
      this.projectHealth[this.activeProjectId]?.model ??
      'connecting…'
    );
  }

  get modelDisplayName(): string | null {
    return (
      this.activeThread.modelDisplayName ??
      this.projectHealth[this.activeProjectId]?.modelDisplayName ??
      null
    );
  }

  get reasoningEffort(): ReasoningEffort | null {
    return (
      this.activeThread.reasoningEffort ??
      this.projectHealth[this.activeProjectId]?.reasoningEffort ??
      null
    );
  }

  get contextWindow(): number | null {
    return (
      this.activeThread.contextWindow ??
      this.projectHealth[this.activeProjectId]?.contextWindow ??
      null
    );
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

  get plugins(): PluginSummary[] {
    return this.projectHealth[this.activeProjectId]?.plugins ?? [];
  }

  get pluginErrors(): PluginLoadError[] {
    return this.projectHealth[this.activeProjectId]?.pluginErrors ?? [];
  }

  get untrustedItems(): string[] {
    return this.projectHealth[this.activeProjectId]?.untrustedItems ?? this.customizations.untrusted;
  }

  get customThemes(): CustomThemeMeta[] {
    return this.customizations.themes;
  }

  get customizationStyles(): WebAssetMeta[] {
    return this.customizations.styles;
  }

  get customizationScripts(): WebAssetMeta[] {
    return this.customizations.scripts;
  }

  get customizationErrors(): Array<{ source: string; error: string }> {
    return this.customizations.errors;
  }

  get extensionsSnapshot(): ExtensionsSnapshot | null {
    return this.projectExtensions[this.activeProjectId] ?? null;
  }

  get statusChips(): StatusChip[] {
    const tChips = this.activeThread.statusChips;
    if (tChips.length > 0) return tChips;
    return this.projectHealth[this.activeProjectId]?.statusChips ?? [];
  }

  get sessions(): SessionSummary[] {
    return this.projectSessions[this.activeProjectId] ?? [];
  }

  get models(): ModelChoice[] {
    return this.projectModels[this.activeProjectId] ?? [];
  }

  get workspaceFiles(): string[] {
    const key = this.activeProjectId === SCRATCH_PROJECT_ID
      ? threadKey(this.activeProjectId, this.activeThreadId)
      : this.activeProjectId;
    return this.projectFiles[key] ?? [];
  }

  get pendingInterrupts(): InterruptPrompt[] {
    return this.activeThread.pendingInterrupts;
  }

  get pendingAskUser(): AskUserPrompt | null {
    return this.activeThread.pendingAskUser;
  }

  get activeQueue(): QueuedPrompt[] {
    return this.activeThread.queue;
  }

  get usage(): UsageTotals {
    return this.activeThread.usage;
  }

  get composerDraft(): string {
    return this.activeThread.composerDraft;
  }

  set composerDraft(val: string) {
    this.activeThread.composerDraft = val;
    this.scheduleDraftPersist(this.activeProjectId, this.activeThreadId, val);
  }

  /** Synchronously flush any debounced composer drafts into localStorage (safe before suspend/reload). */
  flushDrafts(): void {
    if (this.draftSaveTimer !== null) {
      clearTimeout(this.draftSaveTimer);
      this.draftSaveTimer = null;
    }
    if (this.pendingDraftWrites.size === 0) return;
    const map = readDraftMap();
    const now = Date.now();
    for (const [key, text] of this.pendingDraftWrites) {
      if (text) {
        map[key] = { text: text.slice(0, MAX_DRAFT_CHARS), updatedAt: now };
      } else {
        delete map[key];
      }
    }
    this.pendingDraftWrites.clear();
    writeDraftMap(map);
  }

  private scheduleDraftPersist(projectId: string, threadId: string, text: string): void {
    const key = threadKey(projectId, threadId);
    this.pendingDraftWrites.set(key, text);
    // Clearing a draft (e.g. on send) commits immediately so a quick kill never resurrects sent text.
    if (!text) {
      this.flushDrafts();
      return;
    }
    if (this.draftSaveTimer !== null) clearTimeout(this.draftSaveTimer);
    this.draftSaveTimer = setTimeout(() => {
      this.draftSaveTimer = null;
      this.flushDrafts();
    }, this.draftDebounceMs);
  }

  private clearPersistedDraft(projectId: string, threadId: string): void {
    const key = threadKey(projectId, threadId);
    this.pendingDraftWrites.set(key, '');
    this.flushDrafts();
  }

  // ── Aggregate attention & running counters across ALL projects ────────

  get runningThreads(): Array<{ projectId: string; threadId: string; title: string; projectName: string }> {
    const out: Array<{ projectId: string; threadId: string; title: string; projectName: string }> = [];
    for (const [key, st] of Object.entries(this.threadStatusMap)) {
      if (st !== 'running') continue;
      const [projectId, ...rest] = key.split(':');
      const tid = rest.join(':');
      const proj = this.projects.find((p) => p.id === projectId);
      const sess = (this.projectSessions[projectId] ?? []).find((s) => s.session_id === tid);
      const ts = this.threadMap.get(key);
      out.push({
        projectId,
        threadId: tid,
        title: ts?.title || sess?.title || 'Running thread',
        projectName: proj?.name || projectId,
      });
    }
    return out;
  }

  get attentionThreads(): Array<{
    projectId: string;
    threadId: string;
    title: string;
    projectName: string;
    status: ThreadStatus;
  }> {
    const out: Array<{
      projectId: string;
      threadId: string;
      title: string;
      projectName: string;
      status: ThreadStatus;
    }> = [];
    for (const [key, st] of Object.entries(this.threadStatusMap)) {
      if (st !== 'needs_approval' && st !== 'needs_answer') continue;
      const [projectId, ...rest] = key.split(':');
      const tid = rest.join(':');
      const proj = this.projects.find((p) => p.id === projectId);
      const sess = (this.projectSessions[projectId] ?? []).find((s) => s.session_id === tid);
      const ts = this.threadMap.get(key);
      out.push({
        projectId,
        threadId: tid,
        title: ts?.title || sess?.title || 'Needs attention',
        projectName: proj?.name || projectId,
        status: st,
      });
    }
    return out;
  }

  get totalAttentionCount(): number {
    return this.attentionThreads.length;
  }

  get totalRunningCount(): number {
    return this.runningThreads.length;
  }

  /** State of the projects/threads drawer excluding the thread currently on screen. */
  get drawerActivity(): DrawerActivity {
    return summarizeDrawerActivity({
      activeKey: threadKey(this.activeProjectId, this.activeThreadId),
      projectIds: this.sidebarProjectIds,
      projectSessions: this.projectSessions,
      threadStatusMap: this.threadStatusMap,
      nowMs: this.lifecycleNow,
    });
  }

  getThreadStatus(projectId: string, threadId: string): ThreadStatus {
    return this.threadStatusMap[threadKey(projectId, threadId)] ?? 'idle';
  }

  private syncThreadStatus(projectId: string, threadId: string, status: ThreadStatus): void {
    const key = threadKey(projectId, threadId);
    if (this.threadStatusMap[key] !== status) {
      this.threadStatusMap = { ...this.threadStatusMap, [key]: status };
    }
    const started = this.threadRunStartedMap[key];
    if (status === 'running' && !started) {
      this.threadRunStartedMap = { ...this.threadRunStartedMap, [key]: new Date().toISOString() };
    } else if ((status === 'idle' || status === 'error') && started) {
      const { [key]: _ended, ...rest } = this.threadRunStartedMap;
      this.threadRunStartedMap = rest;
    }
    this.syncDocumentTitle();
  }

  syncDocumentTitle(): void {
    if (typeof document === 'undefined') return;
    const attn = this.totalAttentionCount;
    const running = this.totalRunningCount;
    const baseTitle = this.activeSessionTitle || this.workspaceName || 'Ara';
    if (attn > 0) {
      document.title = `(${attn}) ${baseTitle} · Ara`;
    } else if (running > 0) {
      document.title = `… ${baseTitle} · Ara`;
    } else {
      document.title = `${baseTitle} · Ara`;
    }
  }

  // ── UI announcements, toasts, theme & layout ──────────────────────────

  announce(msg: string) {
    if (typeof document !== 'undefined') {
      const notify = (document as Document & { ariaNotify?: (text: string) => void }).ariaNotify;
      if (typeof notify === 'function') {
        try {
          notify.call(document, msg);
          return;
        } catch {
          // Fall back to live region below
        }
      }
    }
    this.liveAnnouncement = '';
    queueMicrotask(() => {
      this.liveAnnouncement = msg;
    });
  }

  private scheduleToastTimeout(id: number, durationMs: number) {
    if (typeof window === 'undefined') return;
    if (this.toastTimer !== null) window.clearTimeout(this.toastTimer);
    this.toastRemainingMs = durationMs;
    this.toastDeadlineMs = Date.now() + durationMs;
    this.toastTimer = window.setTimeout(() => {
      if (this.toast?.id === id) this.toast = null;
      this.toastTimer = null;
      this.toastRemainingMs = 0;
    }, durationMs);
  }

  showToast(text: string, tone: 'info' | 'warning' | 'error' = 'info') {
    const id = ++this.toastSeq;
    this.toast = { id, text, tone };
    this.announce(text);
    const durationMs = tone === 'error' ? 4800 : tone === 'warning' ? 3800 : 2600;
    this.scheduleToastTimeout(id, durationMs);
  }

  pauseToastTimer() {
    if (this.toastTimer !== null && typeof window !== 'undefined') {
      window.clearTimeout(this.toastTimer);
      this.toastTimer = null;
      this.toastRemainingMs = Math.max(800, this.toastDeadlineMs - Date.now());
    }
  }

  resumeToastTimer() {
    if (!this.toast || this.toastTimer !== null) return;
    const ms = this.toastRemainingMs > 0 ? this.toastRemainingMs : 1800;
    this.scheduleToastTimeout(this.toast.id, ms);
  }

  dismissToast() {
    if (this.toastTimer !== null && typeof window !== 'undefined') {
      window.clearTimeout(this.toastTimer);
      this.toastTimer = null;
    }
    this.toastRemainingMs = 0;
    this.toast = null;
  }

  private scheduleUndoTimeout(durationMs: number) {
    if (typeof window === 'undefined') return;
    if (this.undoTimer !== null) window.clearTimeout(this.undoTimer);
    this.undoRemainingMs = durationMs;
    this.undoDeadlineMs = Date.now() + durationMs;
    this.undoTimer = window.setTimeout(() => {
      this.undoDismiss = null;
      this.undoTimer = null;
      this.undoRemainingMs = 0;
    }, durationMs);
  }

  pauseUndoTimer() {
    if (this.undoTimer !== null && typeof window !== 'undefined') {
      window.clearTimeout(this.undoTimer);
      this.undoTimer = null;
      this.undoRemainingMs = Math.max(1500, this.undoDeadlineMs - Date.now());
    }
  }

  resumeUndoTimer() {
    if (!this.undoDismiss || this.undoTimer !== null) return;
    const ms = this.undoRemainingMs > 0 ? this.undoRemainingMs : 3000;
    this.scheduleUndoTimeout(ms);
  }

  dismissUndo() {
    if (this.undoTimer !== null && typeof window !== 'undefined') {
      window.clearTimeout(this.undoTimer);
      this.undoTimer = null;
    }
    this.undoRemainingMs = 0;
    this.undoDismiss = null;
  }

  setTheme(choice: ThemeChoice) {
    this.theme = choice;
    try {
      localStorage.setItem(THEME_STORAGE_KEY, choice);
    } catch {
      // ignore
    }
    this.applyThemeAttribute();
  }

  setPreset(choice: PresetChoice) {
    this.preset = choice;
    try {
      localStorage.setItem(PRESET_STORAGE_KEY, choice);
    } catch {
      // ignore
    }
    this.applyThemeAttribute({ forceSeedSync: true });
  }

  toggleSidebar() {
    this.sidebarCollapsed = !this.sidebarCollapsed;
    try {
      localStorage.setItem(SIDEBAR_STORAGE_KEY, String(this.sidebarCollapsed));
    } catch {
      // ignore
    }
  }

  toggleProjectExpanded(projectId: string) {
    const currentlyCollapsed = Boolean(this.collapsedProjects[projectId]);
    const nextCollapsed = !currentlyCollapsed;
    this.collapsedProjects = { ...this.collapsedProjects, [projectId]: nextCollapsed };
    if (projectId === SCRATCH_PROJECT_ID) {
      this.scratchExpanded = !nextCollapsed;
      try {
        localStorage.setItem(SCRATCH_EXPANDED_KEY, String(this.scratchExpanded));
      } catch {
        // ignore
      }
    }
    // Lazily hydrate project's session list & event stream when expanded.
    if (!nextCollapsed && !this.projectHealth[projectId]) {
      void this.connectProject(projectId);
    }
  }

  applyThemeAttribute(opts?: { forceSeedSync?: boolean }) {
    if (typeof document === 'undefined') return;
    const root = document.documentElement;
    const meta = document.querySelector('meta[name="color-scheme"]');
    if (this.theme === 'system') {
      root.removeAttribute('data-theme');
      meta?.setAttribute('content', 'light dark');
    } else {
      root.setAttribute('data-theme', this.theme);
      meta?.setAttribute('content', this.theme);
    }
    if (this.preset === 't3-slate') {
      root.removeAttribute('data-preset');
    } else {
      root.setAttribute('data-preset', this.preset);
    }
    this.syncThemeColorMeta();
    // Keep pre-paint inline seed overrides & localStorage cache intact until customizations load
    // (or user explicitly switches presets), preventing FOUC on reload!
    if (!this.customizations.loaded && !opts?.forceSeedSync) {
      return;
    }
    root.style.removeProperty('color-scheme');
    for (const k of ['--canvas', '--sidebar', '--ink', '--accent', '--accent-ink', '--ok', '--warn', '--err', '--code-bg']) {
      root.style.removeProperty(k);
    }
    const customTheme = this.customizations.themes.find((t) => t.id === this.preset);
    try {
      if (customTheme) {
        const modes = Array.isArray(customTheme.modes)
          ? customTheme.modes
          : [customTheme.dark ? 'dark' : 'light'];
        localStorage.setItem(
          CUSTOM_SEEDS_STORAGE_KEY,
          JSON.stringify({
            id: customTheme.id,
            dark: customTheme.dark,
            modes,
            seeds: customTheme.seeds,
          }),
        );
      } else {
        localStorage.removeItem(CUSTOM_SEEDS_STORAGE_KEY);
      }
    } catch {
      // ignore
    }
    this.syncThemeColorMeta();
  }

  private syncThemeColorMeta() {
    if (
      typeof document === 'undefined' ||
      typeof window === 'undefined' ||
      typeof window.getComputedStyle !== 'function' ||
      typeof document.querySelectorAll !== 'function'
    ) {
      return;
    }
    try {
      const resolvedBg = window.getComputedStyle(document.documentElement).backgroundColor;
      if (!resolvedBg || resolvedBg === 'rgba(0, 0, 0, 0)' || resolvedBg === 'transparent') {
        return;
      }
      const metas = document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]');
      if (this.theme === 'light' || this.theme === 'dark') {
        for (const el of metas) {
          el.setAttribute('content', resolvedBg);
        }
      } else {
        const prefersDark =
          typeof window.matchMedia === 'function' &&
          window.matchMedia('(prefers-color-scheme: dark)').matches;
        for (const el of metas) {
          const media = el.getAttribute('media') ?? '';
          if (media.includes('dark')) {
            el.setAttribute('content', prefersDark ? resolvedBg : '#0a0a0a');
          } else if (media.includes('light')) {
            el.setAttribute('content', prefersDark ? '#ffffff' : resolvedBg);
          }
        }
      }
    } catch {
      // ignore
    }
  }

  setAuthToken(token: string, remember: boolean = this.rememberAuthToken) {
    const next = token.trim();
    if (this.authToken !== next) clientPerf.resetQueueForAuthChange();
    this.authToken = next;
    this.rememberAuthToken = remember;
    try {
      if (this.authToken) sessionStorage.setItem(TOKEN_STORAGE_KEY, this.authToken);
      else sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    } catch {
      // ignore
    }
    try {
      // The token is copied to localStorage only while the user has opted in; opting out removes it.
      if (remember) localStorage.setItem(TOKEN_REMEMBER_KEY, '1');
      else localStorage.removeItem(TOKEN_REMEMBER_KEY);
      if (remember && this.authToken) localStorage.setItem(TOKEN_STORAGE_KEY, this.authToken);
      else localStorage.removeItem(TOKEN_STORAGE_KEY);
    } catch {
      // ignore
    }
  }

  // ── Hash URL routing (`#/p/<projectId>/t/<threadId>`) ─────────────────

  private parseLocationHash(): { projectId?: string; threadId?: string } {
    if (typeof window === 'undefined') return {};
    const raw = window.location.hash.replace(/^#/, '');
    const mProj = /^\/p\/([^/]+)\/t\/([^/]+)/.exec(raw);
    if (mProj) {
      return {
        projectId: decodeURIComponent(mProj[1]),
        threadId: decodeURIComponent(mProj[2]),
      };
    }
    const mThread = /^\/t\/([^/]+)/.exec(raw);
    if (mThread) {
      return { threadId: decodeURIComponent(mThread[1]) };
    }
    return {};
  }

  private pushLocationHash(projectId: string, threadId: string) {
    if (typeof window === 'undefined') return;
    const target = this.hubEnabled
      ? `#/p/${encodeURIComponent(projectId)}/t/${encodeURIComponent(threadId)}`
      : `#/t/${encodeURIComponent(threadId)}`;
    if (window.location.hash !== target) {
      window.history.replaceState(null, '', target);
    }
  }

  // ── Lifecycle: bootstrap, project connections, multiplexed SSE ────────

  private clearReconnectTimer() {
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
  }

  private clearHydrationRetryTimer() {
    if (this.hydrationRetryTimer !== null) {
      clearTimeout(this.hydrationRetryTimer);
      this.hydrationRetryTimer = null;
    }
  }

  private stopAllStreams() {
    for (const st of this.projectInternal.values()) {
      st.streamAbort?.abort();
      st.streamAbort = null;
    }
    this.activeStreamProjectId = null;
  }

  private async fetchWithTimeout<T>(fn: (signal: AbortSignal) => Promise<T>, timeoutMs = this.requestTimeoutMs): Promise<T> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      return await fn(controller.signal);
    } finally {
      clearTimeout(timer);
    }
  }

  private scheduleConnectRetry() {
    if (this.reconnectTimer !== null || this.authRequired || this.pausedForBackground || !isPageVisible() || isBrowserOffline()) {
      return;
    }
    const delay = this.reconnectBackoffMs;
    this.reconnectBackoffMs = Math.min(this.reconnectBackoffMs * 2, 10_000);
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      if (this.pausedForBackground || !isPageVisible() || isBrowserOffline() || this.authRequired) return;
      if (!this.hasConnectedOnce) {
        void this.connect();
      } else {
        void this.resyncAndReconnectActiveProject();
      }
    }, delay);
  }

  private scheduleHydrationRetry(projectId: string, threadId: string) {
    this.clearHydrationRetryTimer();
    if (this.authRequired || this.pausedForBackground || !isPageVisible() || isBrowserOffline()) {
      return;
    }
    const delay = this.reconnectBackoffMs;
    this.reconnectBackoffMs = Math.min(this.reconnectBackoffMs * 2, 10_000);
    this.hydrationRetryTimer = setTimeout(() => {
      this.hydrationRetryTimer = null;
      if (
        this.pausedForBackground ||
        !isPageVisible() ||
        isBrowserOffline() ||
        this.authRequired ||
        this.activeProjectId !== projectId ||
        this.activeThreadId !== threadId
      ) {
        return;
      }
      void (async () => {
        const ok = await this.hydrateThread(projectId, threadId);
        if (ok) {
          this.reconnectBackoffMs = this.initialConnectBackoffMs;
          this.connected = true;
          this.connectionStatus = 'connected';
          this.connectionError = null;
          this.versionCounter++;
          this.startMultiplexedStream(projectId);
        }
      })();
    }, delay);
  }

  private restoreStandaloneOfflineRoute() {
    if (this.parseLocationHash().threadId) return;
    const saved = readPersistedLastRoute();
    if (!saved) return;
    this.activeProjectId = saved.projectId;
    this.activeThreadId = saved.threadId;
    this.ensureThread(saved.projectId, saved.threadId);
    this.versionCounter++;
  }

  async connect(): Promise<boolean> {
    if (this.connectInFlight) return this.connectInFlight;
    const run = this.performConnect();
    this.connectInFlight = run;
    try {
      return await run;
    } finally {
      if (this.connectInFlight === run) {
        this.connectInFlight = null;
      }
    }
  }

  private async performConnect(): Promise<boolean> {
    clientPerf.configure();
    this.applyThemeAttribute();
    this.installWindowListeners();
    this.clearReconnectTimer();
    this.clearHydrationRetryTimer();
    this.pausedForBackground = !isPageVisible();

    if (isBrowserOffline()) {
      this.connected = false;
      this.connectionStatus = 'offline';
      this.connectionError = 'Offline — waiting for network connection.';
      if (!this.hasConnectedOnce) {
        this.restoreStandaloneOfflineRoute();
      }
      return false;
    }

    this.connectionError = null;
    this.connectionStatus = 'reconnecting';
    try {
      const health = await this.fetchWithTimeout((signal) =>
        fetchHealth({ baseUrl: '', token: this.authToken || null }, signal),
      );
      this.hasConnectedOnce = true;
      this.connected = true;
      this.connectionStatus = 'connected';
      this.authRequired = false;
      this.connectionError = null;
      this.reconnectBackoffMs = this.initialConnectBackoffMs;

      if (health.hubEnabled && Array.isArray(health.projects) && health.projects.length > 0) {
        this.hubEnabled = true;
        this.primaryProjectId = health.primaryProjectId || health.projects.find((p) => p.is_primary)?.id || DEFAULT_PROJECT_ID;
        this.projects = health.projects;
      } else {
        this.hubEnabled = false;
        this.primaryProjectId = DEFAULT_PROJECT_ID;
        this.projects = [
          {
            id: DEFAULT_PROJECT_ID,
            name: health.workspaceName || 'Ara',
            path: health.workspaceDir || '',
            agent: health.agentName || 'ara',
            is_scratch: false,
            is_primary: true,
            color: 'blue',
            git_branch: health.gitBranch ?? null,
            baseUrl: '',
            workerStatus: 'in-process',
          },
        ];
      }

      const hashRoute = this.parseLocationHash();
      let effectiveRoute: { projectId?: string; threadId?: string } = hashRoute;
      // Browser tabs and the installed PWA behave the same: a bare `/` reopens the last thread.
      if (!hashRoute.threadId) {
        const saved = readPersistedLastRoute();
        if (saved) {
          const validProject = !this.hubEnabled || this.projects.some((p) => p.id === saved.projectId);
          if (validProject) {
            effectiveRoute = {
              projectId: this.hubEnabled ? saved.projectId : this.primaryProjectId,
              threadId: saved.threadId,
            };
          }
        }
      }

      const targetProject =
        effectiveRoute.projectId && this.projects.some((p) => p.id === effectiveRoute.projectId)
          ? effectiveRoute.projectId
          : this.primaryProjectId;

      this.activeProjectId = targetProject;
      this.applyProjectHealth(this.primaryProjectId, health);
      await this.refreshSessionsForProject(this.primaryProjectId);
      void this.refreshWorkspaceFiles(undefined, this.primaryProjectId);

      // If hash or saved standalone route targeted a secondary project or Scratch, connect it first.
      if (targetProject !== this.primaryProjectId) {
        await this.connectProject(targetProject, { wake: false });
      }

      // Hydrate the active thread BEFORE opening the long-lived SSE stream so HTTP/1.1
      // connection slots are not held by SSE while the initial snapshot is still loading.
      if (effectiveRoute.threadId) {
        await this.selectThread(targetProject, effectiveRoute.threadId);
      } else {
        const freshId = health.threadId || makeId('thread');
        this.activeThreadId = freshId;
        this.ensureThread(targetProject, freshId).hydrated = true;
        this.versionCounter++;
        this.pushLocationHash(targetProject, freshId);
      }

      // Hold at most one long-lived SSE stream per tab (active project only).
      if (this.connected) {
        this.startMultiplexedStream(this.activeProjectId);
      }

      if (this.webLayout === 'canvas-first') {
        void this.ensureDefaultCanvasApplied();
      }

      // If Scratch is expanded, pre-load its metadata quietly (without opening a second SSE stream).
      if (this.hubEnabled && this.scratchExpanded && targetProject !== SCRATCH_PROJECT_ID) {
        void this.connectProject(SCRATCH_PROJECT_ID);
      }

      void this.loadActiveCustomizations(targetProject, true);
      this.syncDocumentTitle();
      this.announce(`Connected to ${this.workspaceName}`);
      return true;
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        this.connected = false;
        this.connectionStatus = 'offline';
        return false;
      }
      this.connected = false;
      const offline = isBrowserOffline();
      this.connectionStatus = offline ? 'offline' : 'reconnecting';
      this.connectionError = offline
        ? 'Offline — waiting for network connection.'
        : err instanceof Error && err.name === 'AbortError'
          ? 'Timed out connecting to server — retrying…'
          : err instanceof Error
            ? err.message
            : String(err);
      if (!this.hasConnectedOnce) {
        this.restoreStandaloneOfflineRoute();
      }
      this.scheduleConnectRetry();
      return false;
    }
  }

  /**
   * Only the active project holds an SSE stream (one long-lived connection per tab), so the sidebar's
   * running / needs-attention indicators for the other connected projects come from a cheap `/health`
   * poll while the page is visible: every few seconds while one of them is busy, rarely otherwise.
   */
  private scheduleBackgroundStatusPoll() {
    if (this.backgroundStatusTimer !== null) return;
    if (this.pausedForBackground || !isPageVisible()) return;
    const others = this.backgroundProjectIds();
    if (others.length === 0) return;
    const busy = others.some((pid) =>
      Object.entries(this.threadStatusMap).some(
        ([key, status]) => status !== 'idle' && key.startsWith(threadKey(pid, '')),
      ),
    );
    const timer = setTimeout(() => {
      this.backgroundStatusTimer = null;
      void this.pollBackgroundProjectStatuses().finally(() => this.scheduleBackgroundStatusPoll());
    }, busy ? 4000 : 20000);
    (timer as { unref?: () => void }).unref?.();
    this.backgroundStatusTimer = timer;
  }

  private clearBackgroundStatusPoll() {
    if (this.backgroundStatusTimer !== null) clearTimeout(this.backgroundStatusTimer);
    this.backgroundStatusTimer = null;
  }

  private backgroundProjectIds(): string[] {
    const ids: string[] = [];
    for (const [pid, st] of this.projectInternal) {
      if (pid !== this.activeProjectId && st.connected && st.health?.workerStatus !== "stopped") ids.push(pid);
    }
    return ids;
  }

  async pollBackgroundProjectStatuses(): Promise<void> {
    if (this.pausedForBackground || !isPageVisible() || isBrowserOffline()) return;
    await Promise.all(
      this.backgroundProjectIds().map(async (pid) => {
        let health: HealthResponse;
        try {
          health = await this.fetchWithTimeout((signal) => fetchHealth(this.reqOptsFor(pid), signal));
        } catch {
          return; // transient; the next poll or an explicit connect reports real failures
        }
        if (pid === this.activeProjectId) return; // became active while the request was in flight
        const prefix = threadKey(pid, '');
        const reported = health.threadStatuses ?? {};
        const before = this.threadStatusMap;
        let finished = false;
        // preserveSeq: no events were consumed, so the catch-up cursor must not move.
        this.applyProjectHealth(pid, health, { preserveSeq: true });
        const next = { ...this.threadStatusMap };
        for (const [key, prev] of Object.entries(before)) {
          if (!key.startsWith(prefix)) continue;
          const tid = key.slice(prefix.length);
          // A thread the server no longer reports has gone idle.
          if (!(tid in reported)) next[key] = 'idle';
          if (prev !== 'idle' && prev !== 'error' && (next[key] === 'idle' || next[key] === 'error')) finished = true;
        }
        this.threadStatusMap = next;
        // A background run ended: its summary now carries the completion the Done status reads.
        if (finished) void this.refreshSessionsForProject(pid);
      }),
    );
    this.syncDocumentTitle();
  }

  private pauseForBackground() {
    this.flushDrafts();
    this.pausedForBackground = true;
    this.clearBackgroundStatusPoll();
    this.clearReconnectTimer();
    this.clearHydrationRetryTimer();
    this.stopAllStreams();
  }

  private async resumeFromBackground() {
    this.pausedForBackground = false;
    if (isBrowserOffline()) {
      this.handleOffline();
      return;
    }
    if (this.authRequired) return;
    if (!this.hasConnectedOnce) {
      this.reconnectBackoffMs = this.initialConnectBackoffMs;
      await this.connect();
      return;
    }
    await this.resyncAndReconnectActiveProject();
    void this.pollBackgroundProjectStatuses().finally(() => this.scheduleBackgroundStatusPoll());
  }

  private handleOffline() {
    this.clearReconnectTimer();
    this.clearHydrationRetryTimer();
    this.stopAllStreams();
    this.connected = false;
    this.connectionStatus = 'offline';
    this.connectionError = 'Offline — waiting for network connection.';
  }

  private async handleOnline() {
    if (this.pausedForBackground || !isPageVisible() || this.authRequired) return;
    this.clearReconnectTimer();
    this.clearHydrationRetryTimer();
    this.reconnectBackoffMs = this.initialConnectBackoffMs;
    if (!this.hasConnectedOnce) {
      await this.connect();
      return;
    }
    await this.resyncAndReconnectActiveProject();
  }

  private async resyncAndReconnectActiveProject(): Promise<void> {
    if (this.pausedForBackground || !isPageVisible() || isBrowserOffline() || this.authRequired) {
      return;
    }
    const projectId = this.activeProjectId;
    this.stopAllStreams();
    this.connectionStatus = 'reconnecting';
    try {
      const health = await this.fetchWithTimeout((signal) =>
        fetchHealth(this.reqOptsFor(projectId), signal),
      );
      if (this.pausedForBackground || !isPageVisible()) return;
      const st = this.getProjectInternal(projectId);
      if (typeof health.lastSeq === 'number' && st.lastSeq > 0 && health.lastSeq < st.lastSeq) {
        this.resetProjectJournal(projectId);
      }
      // Preserve `st.lastSeq` across reconnects so `/threads/events?after=<lastSeq>` replays
      // every missed event (while ThreadStore deduplicates against the refreshed snapshot).
      this.applyProjectHealth(projectId, health, { preserveSeq: true });
      this.connected = true;
      this.connectionStatus = 'connected';
      this.connectionError = null;
      this.reconnectBackoffMs = this.initialConnectBackoffMs;
      await this.resyncAfterReconnect(projectId);
      if (this.activeProjectId === projectId && !this.pausedForBackground && isPageVisible()) {
        this.startMultiplexedStream(projectId);
      }
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        this.connected = false;
        this.connectionStatus = 'offline';
        return;
      }
      this.connected = false;
      const offline = isBrowserOffline();
      this.connectionStatus = offline ? 'offline' : 'reconnecting';
      this.connectionError = offline
        ? 'Offline — waiting for network connection.'
        : 'Connection lost — reconnecting…';
      this.scheduleConnectRetry();
    }
  }

  private async resyncAfterReconnect(projectId: string, { probe = false } = {}): Promise<void> {
    if (probe && this.hubEnabled && projectId !== this.primaryProjectId) {
      try {
        const health = await this.fetchWithTimeout((signal) => fetchHealth(this.reqOptsFor(projectId), signal));
        this.applyProjectHealth(projectId, health, { preserveSeq: true, rehydrateOnRestart: false });
      } catch {
        return;
      }
    }
    void this.refreshSessionsForProject(projectId);
    if (projectId !== this.activeProjectId) return;
    if (this.projectHealth[projectId]?.workerStatus === 'stopped') return;
    void this.refreshContext();
    const threadId = this.activeThreadId;
    if (this.fallbackRunAborts.has(threadKey(projectId, threadId))) return;
    const thread = this.threadMap.get(threadKey(projectId, threadId));
    const isKnownSession = (this.projectSessions[projectId] ?? []).some((s) => s.session_id === threadId);
    const hasActivity = Boolean(thread && (thread.items.length > 0 || thread.isRunning || !thread.hydrated));
    if (isKnownSession || hasActivity) {
      await this.hydrateThread(projectId, threadId);
      this.versionCounter++;
    }
  }

  private installWindowListeners() {
    if (typeof window === 'undefined') return;
    if (!this.hashListener) {
      this.hashListener = () => {
        const route = this.parseLocationHash();
        if (!route.threadId) return;
        const pid = route.projectId || this.activeProjectId;
        if (pid !== this.activeProjectId || route.threadId !== this.activeThreadId) {
          void this.selectThread(pid, route.threadId);
        }
      };
      window.addEventListener('hashchange', this.hashListener);
    }
    if (!this.beforeUnloadListener) {
      this.beforeUnloadListener = (e: BeforeUnloadEvent) => {
        this.flushDrafts();
        // Only warn if a non-detached fallback stream is active
        if (this.fallbackRunAborts.size > 0) {
          e.preventDefault();
        }
      };
      window.addEventListener('beforeunload', this.beforeUnloadListener);
    }
    if (!this.visibilityListener && typeof document !== 'undefined') {
      this.visibilityListener = () => {
        if (document.visibilityState === 'hidden') {
          this.pauseForBackground();
        } else {
          void this.resumeFromBackground();
        }
      };
      document.addEventListener('visibilitychange', this.visibilityListener);
    }
    if (!this.pageHideListener) {
      this.pageHideListener = () => {
        this.pauseForBackground();
      };
      window.addEventListener('pagehide', this.pageHideListener);
    }
    if (!this.pageShowListener) {
      this.pageShowListener = (e: PageTransitionEvent) => {
        if (isPageVisible() && (e.persisted || this.pausedForBackground || !this.connected)) {
          void this.resumeFromBackground();
        }
      };
      window.addEventListener('pageshow', this.pageShowListener);
    }
    if (!this.onlineListener) {
      this.onlineListener = () => {
        void this.handleOnline();
      };
      window.addEventListener('online', this.onlineListener);
    }
    if (!this.offlineListener) {
      this.offlineListener = () => {
        this.handleOffline();
      };
      window.addEventListener('offline', this.offlineListener);
    }
    if (!this.colorSchemeListener && typeof window.matchMedia === 'function') {
      try {
        this.colorSchemeMedia = window.matchMedia('(prefers-color-scheme: dark)');
        this.colorSchemeListener = () => {
          if (this.theme === 'system') this.syncThemeColorMeta();
        };
        this.colorSchemeMedia.addEventListener('change', this.colorSchemeListener);
      } catch {
        // ignore matchMedia quirks
      }
    }
  }

  private applyProjectHealth(
    projectId: string,
    health: HealthResponse,
    opts?: { preserveSeq?: boolean; rehydrateOnRestart?: boolean },
  ) {
    this.projectHealth = { ...this.projectHealth, [projectId]: health };
    const st = this.getProjectInternal(projectId);
    const restarted = Boolean(health.runtimeId && st.runtimeId && health.runtimeId !== st.runtimeId);
    if (health.runtimeId) st.runtimeId = health.runtimeId;
    if (restarted) this.resetProjectJournal(projectId);
    st.health = health;
    if (restarted && projectId === this.activeProjectId && opts?.rehydrateOnRestart !== false) {
      void this.resyncAfterReconnect(projectId);
    }
    st.connected = true;
    if (!opts?.preserveSeq && typeof health.lastSeq === 'number' && health.lastSeq > st.lastSeq) {
      st.lastSeq = health.lastSeq;
    }
    if (health.threadStatuses) {
      const next = { ...this.threadStatusMap };
      for (const [tid, status] of Object.entries(health.threadStatuses)) {
        next[threadKey(projectId, tid)] = status;
      }
      this.threadStatusMap = next;
    }
    if (health.threadRunStartedAt) {
      const prefix = threadKey(projectId, '');
      const next = Object.fromEntries(
        Object.entries(this.threadRunStartedMap).filter(([key]) => !key.startsWith(prefix)),
      );
      for (const [tid, at] of Object.entries(health.threadRunStartedAt)) next[prefix + tid] = at;
      this.threadRunStartedMap = next;
    }
    if (projectId === this.activeProjectId && !this.webLayoutUserSet) {
      const overrides = parseWebLayoutOverrides();
      if (overrides.layout) {
        this.webLayout = overrides.layout;
      } else if (health.webLayout === 'canvas-first' || health.webLayout === 'chat-first') {
        this.webLayout = health.webLayout;
      }
      if (overrides.canvas) {
        this.defaultCanvasTemplate = overrides.canvas;
      } else if (health.defaultCanvas !== undefined) {
        this.defaultCanvasTemplate = health.defaultCanvas;
      }
      if (typeof health.followAgent === 'boolean') {
        this.followAgent = health.followAgent;
      }
      if (health.copilotDock === 'collapsed') {
        this.copilotOpen = false;
      }
    }
  }

  async connectProject(projectId: string, { wake = false } = {}): Promise<boolean> {
    if (wake && this.hubEnabled && projectId !== this.primaryProjectId) {
      try {
        await wakeProject(this.reqOptsFor(projectId), projectId);
      } catch (err) {
        if (err instanceof UnauthorizedError) this.authRequired = true;
        else this.showToast(err instanceof Error ? err.message : String(err), 'error');
        return false;
      }
    }
    const st = this.getProjectInternal(projectId);
    if (st.loading) return st.connected;
    st.loading = true;
    try {
      const health = await this.fetchWithTimeout((signal) =>
        fetchHealth(this.reqOptsFor(projectId), signal),
      );
      this.applyProjectHealth(projectId, health);
      await this.refreshSessionsForProject(projectId);
      if (health.workerStatus !== 'stopped' && projectId === this.activeProjectId) {
        void this.refreshWorkspaceFiles(undefined, projectId);
        void this.refreshContext();
      }
      // Only hold a long-lived SSE stream for the active project so a tab uses at most one connection.
      if (projectId === this.activeProjectId && this.hasConnectedOnce) {
        this.startMultiplexedStream(projectId);
      }
      this.scheduleBackgroundStatusPoll();
      return true;
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
      } else {
        this.showToast(
          `Could not connect to project: ${err instanceof Error ? err.message : String(err)}`,
          'error',
        );
      }
      return false;
    } finally {
      st.loading = false;
    }
  }

  private startMultiplexedStream(projectId: string) {
    if (this.pausedForBackground || !isPageVisible()) return;
    if (isBrowserOffline()) {
      this.handleOffline();
      return;
    }
    // Enforce a single long-lived SSE connection per tab: close any other project's stream first.
    for (const [pid, other] of this.projectInternal) {
      if (pid !== projectId && other.streamAbort) {
        other.streamAbort.abort();
        other.streamAbort = null;
      }
    }
    const st = this.getProjectInternal(projectId);
    if (st.streamAbort) return;

    const controller = new AbortController();
    st.streamAbort = controller;
    this.activeStreamProjectId = projectId;

    void (async () => {
      let backoffMs = this.initialBackoffMs;
      let hadDropped = false;
      while (!controller.signal.aborted) {
        if (this.pausedForBackground || !isPageVisible() || isBrowserOffline()) {
          break;
        }
        const attemptAbort = new AbortController();
        const onOuterAbort = () => attemptAbort.abort();
        controller.signal.addEventListener('abort', onOuterAbort, { once: true });

        let timedOutOpening = false;
        let openTimer: ReturnType<typeof setTimeout> | null = setTimeout(() => {
          timedOutOpening = true;
          attemptAbort.abort();
        }, this.streamOpenTimeoutMs);
        let stallTimer: ReturnType<typeof setTimeout> | null = null;

        const armStallWatchdog = () => {
          if (stallTimer !== null) clearTimeout(stallTimer);
          stallTimer = setTimeout(() => {
            attemptAbort.abort();
          }, this.streamStallTimeoutMs);
        };
        const clearTimers = () => {
          if (openTimer !== null) {
            clearTimeout(openTimer);
            openTimer = null;
          }
          if (stallTimer !== null) {
            clearTimeout(stallTimer);
            stallTimer = null;
          }
          controller.signal.removeEventListener('abort', onOuterAbort);
        };

        try {
          for await (const ev of streamMultiplexedThreadEvents(
            this.reqOptsFor(projectId),
            st.lastSeq,
            attemptAbort.signal,
            {
              runtimeId: st.runtimeId,
              onOpen: () => {
                if (openTimer !== null) {
                  clearTimeout(openTimer);
                  openTimer = null;
                }
                backoffMs = this.initialBackoffMs;
                armStallWatchdog();
                st.connected = true;
                if (projectId === this.activeProjectId) {
                  const shouldResync = hadDropped || !this.connected;
                  this.connected = true;
                  this.connectionStatus = 'connected';
                  this.connectionError = null;
                  if (shouldResync && hadDropped) {
                    void this.resyncAfterReconnect(projectId, { probe: true });
                  }
                }
                hadDropped = false;
              },
              onActivity: () => {
                armStallWatchdog();
              },
            },
          )) {
            backoffMs = this.initialBackoffMs;
            if (typeof ev.seq === 'number') {
              if (ev.seq <= st.lastSeq) continue;
              st.lastSeq = ev.seq;
            }
            this.handleProjectEvent(projectId, ev);
          }
          clearTimers();
          if (controller.signal.aborted) return;
          // Clean EOF from server/proxy (without client abort) is a disconnect: reconnect with backoff.
          hadDropped = true;
          st.connected = false;
          if (projectId === this.activeProjectId) {
            const offline = isBrowserOffline();
            this.connected = false;
            this.connectionStatus = offline ? 'offline' : 'reconnecting';
            this.connectionError = offline
              ? 'Offline — waiting for network connection.'
              : 'Connection lost — reconnecting…';
          }
          if (isBrowserOffline()) break;
          await abortableDelay(backoffMs, controller.signal);
          backoffMs = Math.min(backoffMs * 2, 10_000);
        } catch (err) {
          clearTimers();
          if (controller.signal.aborted) return;
          if (err instanceof UnauthorizedError) {
            this.authRequired = true;
            this.connected = false;
            this.connectionStatus = 'offline';
            st.connected = false;
            if (st.streamAbort === controller) st.streamAbort = null;
            if (this.activeStreamProjectId === projectId) this.activeStreamProjectId = null;
            return;
          }
          hadDropped = true;
          st.connected = false;
          if (projectId === this.activeProjectId) {
            const offline = isBrowserOffline();
            this.connected = false;
            this.connectionStatus = offline ? 'offline' : 'reconnecting';
            this.connectionError = offline
              ? 'Offline — waiting for network connection.'
              : timedOutOpening
                ? 'Live connection unavailable (too many open tabs or server unreachable) — retrying…'
                : 'Connection lost — reconnecting…';
          }
          if (isBrowserOffline()) break;
          await abortableDelay(backoffMs, controller.signal);
          backoffMs = Math.min(backoffMs * 2, 10_000);
        }
      }
      if (st.streamAbort === controller) {
        st.streamAbort = null;
      }
      if (this.activeStreamProjectId === projectId) {
        this.activeStreamProjectId = null;
      }
    })();
  }

  /**
   * A restarted server numbers its journal from 1 again, so every cursor this
   * tab holds for the project is ahead of it. Reset them so the replay that
   * follows the gap event (and every later event) is applied, not dropped as a
   * duplicate. Runs from the old process are gone: statuses fall back to idle
   * until the replay says otherwise, and inactive threads rehydrate on select.
   */
  private resetProjectJournal(projectId: string) {
    this.getProjectInternal(projectId).lastSeq = 0;
    const prefix = threadKey(projectId, '');
    const isActiveProject = projectId === this.activeProjectId;
    for (const [key, thread] of this.threadMap) {
      if (!key.startsWith(prefix)) continue;
      thread.resetSequence();
      if (!isActiveProject || thread.id !== this.activeThreadId) thread.hydrated = false;
    }
    const statuses = { ...this.threadStatusMap };
    for (const key of Object.keys(statuses)) {
      if (key.startsWith(prefix)) statuses[key] = 'idle';
    }
    this.threadStatusMap = statuses;
    this.syncDocumentTitle();
  }

  private handleProjectEvent(projectId: string, ev: AGUIEvent) {
    const type = String(ev.type || '');
    if (type === 'CUSTOM' && String(ev.name || '') === 'ara.journal.gap') {
      const gap = (ev.value ?? {}) as Record<string, unknown>;
      const wasSleeping = this.projectHealth[projectId]?.workerStatus === 'stopped';
      const interrupted = gap.restarted === true && projectId === this.activeProjectId && this.activeThread.isRunning;
      if (gap.restarted === true) this.resetProjectJournal(projectId);
      if (interrupted) {
        this.activeThread.applyEvent({ type: 'RUN_ERROR', message: 'The project worker restarted during this turn.' }, { isActive: true });
        this.showToast('The project worker restarted during this turn.', 'error');
      }
      if (typeof gap.runtimeId === 'string') {
        const state = this.getProjectInternal(projectId);
        state.runtimeId = gap.runtimeId;

      }
      // Older workers omit the runtime identity and cannot recover a partial transcript.
      if ((!interrupted || typeof gap.runtimeId === "string") && projectId === this.activeProjectId) {
        void this.resyncAfterReconnect(projectId, { probe: wasSleeping });
      } else {
        void this.refreshSessionsForProject(projectId);
      }
      return;
    }

    // Handle project-wide broadcasts BEFORE `if (!tid) return;`!
    if (type === 'CUSTOM' && String(ev.name || '') === 'ara.plugins.reloaded') {
      const val = (ev.value ?? {}) as Record<string, unknown>;
      const health = this.projectHealth[projectId];
      if (health) {
        this.projectHealth = {
          ...this.projectHealth,
          [projectId]: {
            ...health,
            plugins: Array.isArray(val.plugins) ? (val.plugins as PluginSummary[]) : health.plugins,
            pluginErrors: Array.isArray(val.errors) ? (val.errors as PluginLoadError[]) : health.pluginErrors,
            untrustedWorkspace:
              typeof val.untrusted_workspace === 'boolean'
                ? val.untrusted_workspace
                : health.untrustedWorkspace,
            untrustedItems: Array.isArray(val.untrusted_items)
              ? (val.untrusted_items as string[])
              : health.untrustedItems,
          },
        };
      }
      void fetchHealth(this.reqOptsFor(projectId))
        .then((h) => this.applyProjectHealth(projectId, h))
        .catch(() => {});
      if (projectId === this.activeProjectId) {
        void this.loadActiveCustomizations(projectId, true);
      }
      this.customizations.dispatchEvent(projectId, ev);
      return;
    }

    if (type === 'CUSTOM' && String(ev.name || '') === 'ara.session.updated') {
      const val = (ev.value ?? {}) as { summary?: SessionSummary };
      if (val.summary?.session_id) {
        const key = threadKey(projectId, val.summary.session_id);
        this.localFallbackSessions.delete(key);
        const ts = this.threadMap.get(key);
        if (ts && val.summary.title && !ts.title) {
          ts.title = val.summary.title;
          if (projectId === this.activeProjectId && val.summary.session_id === this.activeThreadId) {
            this.syncDocumentTitle();
          }
        }
        this.upsertProjectSession(projectId, val.summary, { preserveLocalTitle: true });
      }
      this.customizations.dispatchEvent(projectId, ev);
      return;
    }

    if (type === 'CUSTOM' && String(ev.name || '') === 'ara.session.deleted') {
      const val = (ev.value ?? {}) as { sessionId?: string };
      if (typeof val.sessionId === 'string' && val.sessionId) {
        this.removeProjectSessionLocal(projectId, val.sessionId);
      }
      this.customizations.dispatchEvent(projectId, ev);
      return;
    }

    if (type === 'ACTIVITY_SNAPSHOT' && String(ev.activityType ?? '') === 'ara.status') {
      const chips = Array.isArray((ev.content as Record<string, unknown> | undefined)?.chips)
        ? ((ev.content as Record<string, unknown>).chips as StatusChip[])
        : [];
      const health = this.projectHealth[projectId];
      if (health) {
        this.projectHealth = {
          ...this.projectHealth,
          [projectId]: { ...health, statusChips: chips },
        };
      }
      if (projectId === this.activeProjectId) {
        this.activeThread.statusChips = chips;
      }
      this.customizations.dispatchEvent(projectId, ev);
      return;
    }

    this.customizations.dispatchEvent(projectId, ev);

    const tid =
      typeof ev.threadId === 'string' && ev.threadId
        ? ev.threadId
        : typeof (ev.value as Record<string, unknown> | undefined)?.threadId === 'string'
          ? String((ev.value as Record<string, unknown>).threadId)
          : null;
    if (!tid) return;

    if (this.fallbackRunAborts.has(threadKey(projectId, tid))) return;
    if (ev.runId) {
      if (this.pendingRunStarts.has(ev.runId)) this.pendingRunStarts.set(ev.runId, true);
      // Journal bookkeeping shares run IDs but is not part of the AG-UI turn stream.
      if (type !== 'CUSTOM' || !JOURNAL_BOOKKEEPING.has(String(ev.name))) {
        clientPerf.recordFirstEvent(ev.runId);
      }
    }

    const isActive = projectId === this.activeProjectId && tid === this.activeThreadId;
    if (
      type === 'CUSTOM' &&
      String(ev.name || '') === 'ara.canvas.activity' &&
      ev.value &&
      typeof ev.value === 'object'
    ) {
      this.handleCanvasActivity(projectId, tid, ev.value as import('../types').CanvasActivityEvent);
      return;
    }
    const thread = this.ensureThread(projectId, tid);
    thread.applyEvent(ev, {
      isActive,
      onNotice: (msg) => {
        if (isActive) this.announce(msg);
      },
      onCanvasCommit: (commit, status) => {
        this.handleCanvasCommit(projectId, tid, commit, status);
      },
    });
    this.syncThreadStatus(projectId, tid, thread.status);
    if (
      type === 'RUN_STARTED' ||
      (type === 'CUSTOM' && String(ev.name || '') === 'ara.user.submitted')
    ) {
      this.ensureThreadInProjectSessions(projectId, thread);
    }
    if (type === 'RUN_FINISHED' || type === 'RUN_ERROR') {
      if (ev.runId) clientPerf.finishRun(ev.runId);
      void this.refreshSessionsForProject(projectId);
      if (isActive) {
        this.versionCounter++;
        void this.refreshContext();
        if (projectId === SCRATCH_PROJECT_ID) void this.refreshWorkspaceFiles();
      }
    }
  }

  disconnect() {
    this.flushDrafts();
    this.draftSyncQueue.clear();
    for (const timer of this.canvasActivityTimers.values()) window.clearTimeout(timer);
    this.canvasActivityTimers.clear();
    this.canvasActivityByInstance = {};
    this.clearBackgroundStatusPoll();
    this.clearReconnectTimer();
    this.clearHydrationRetryTimer();
    this.customizations.dispose();
    clientPerf.resetQueueForAuthChange();
    this.stopAllStreams();
    for (const ac of this.fallbackRunAborts.values()) {
      ac.abort();
    }
    this.fallbackRunAborts.clear();
    if (typeof window !== 'undefined') {
      if (this.hashListener) {
        window.removeEventListener('hashchange', this.hashListener);
        this.hashListener = null;
      }
      if (this.beforeUnloadListener) {
        window.removeEventListener('beforeunload', this.beforeUnloadListener);
        this.beforeUnloadListener = null;
      }
      if (this.pageHideListener) {
        window.removeEventListener('pagehide', this.pageHideListener);
        this.pageHideListener = null;
      }
      if (this.pageShowListener) {
        window.removeEventListener('pageshow', this.pageShowListener);
        this.pageShowListener = null;
      }
      if (this.onlineListener) {
        window.removeEventListener('online', this.onlineListener);
        this.onlineListener = null;
      }
      if (this.offlineListener) {
        window.removeEventListener('offline', this.offlineListener);
        this.offlineListener = null;
      }
    }
    if (typeof document !== 'undefined' && this.visibilityListener) {
      document.removeEventListener('visibilitychange', this.visibilityListener);
      this.visibilityListener = null;
    }
    if (this.colorSchemeMedia && this.colorSchemeListener) {
      this.colorSchemeMedia.removeEventListener('change', this.colorSchemeListener);
      this.colorSchemeMedia = null;
      this.colorSchemeListener = null;
    }
  }

  // ── Project CRUD & directory browser ──────────────────────────────────

  async refreshProjects() {
    if (!this.hubEnabled) return;
    try {
      const data = await fetchProjects({ baseUrl: '', token: this.authToken || null });
      this.primaryProjectId = data.primaryProjectId;
      this.projects = data.projects;
    } catch {
      // ignore
    }
  }

  async addProjectWorkspace(input: AddProjectInput, instructions?: string): Promise<ProjectInfo> {
    const data = await addProject(
      { baseUrl: '', token: this.authToken || null },
      input,
    );
    this.projects = data.projects;
    this.collapsedProjects = { ...this.collapsedProjects, [data.project.id]: false };
    this.announce(`Added project ${data.project.name}`);
    if (input.mode === 'chat' && instructions?.trim()) {
      try {
        await patchContextInstructions(this.reqOptsFor(data.project.id), instructions);
      } catch (err) {
        this.showToast(`Project added, but instructions could not be saved: ${err instanceof Error ? err.message : String(err)}`, 'error');
      }
    }
    this.resetToBlankThread(data.project.id);
    await this.connectProject(data.project.id, { wake: true });
    return data.project;
  }

  async removeProjectWorkspace(projectId: string): Promise<boolean> {
    try {
      const data = await deleteProject({ baseUrl: '', token: this.authToken || null }, projectId);
      const st = this.projectInternal.get(projectId);
      st?.streamAbort?.abort();
      this.projectInternal.delete(projectId);
      this.projects = data.projects;
      if (this.activeProjectId === projectId) {
        this.resetToBlankThread(this.primaryProjectId);
      }
      this.showToast('Project removed from sidebar (files on disk untouched)', 'info');
      return true;
    } catch (err) {
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
      return false;
    }
  }

  async browseFsDirs(path?: string | null): Promise<DirectoryListing> {
    return await browseDirectories({ baseUrl: '', token: this.authToken || null }, path);
  }

  // ── Session listing, switching, Quick Work / Scratch ──────────────────

  private ensureProjectExpanded(projectId: string) {
    if (!this.collapsedProjects[projectId]) return;
    this.collapsedProjects = { ...this.collapsedProjects, [projectId]: false };
    if (projectId === SCRATCH_PROJECT_ID) {
      this.scratchExpanded = true;
      try {
        localStorage.setItem(SCRATCH_EXPANDED_KEY, 'true');
      } catch {
        // ignore
      }
    }
  }

  private makeLocalSessionSummary(
    projectId: string,
    threadId: string,
    opts?: { title?: string },
  ): SessionSummary {
    const now = new Date().toISOString();
    const health = this.projectHealth[projectId];
    const proj = this.projects.find((p) => p.id === projectId);
    const ts = this.threadMap.get(threadKey(projectId, threadId));
    return {
      session_id: threadId,
      title: opts?.title ?? ts?.title ?? '',
      workspace_dir: proj?.path ?? health?.workspaceDir ?? undefined,
      agent_name: projectId === SCRATCH_PROJECT_ID ? this.lastChatAgent : health?.agentName ?? proj?.agent ?? null,
      model: ts?.modelLabel ?? health?.model ?? null,
      reasoning_effort: ts?.reasoningEffort ?? health?.reasoningEffort ?? null,
      created_at: now,
      updated_at: now,
      message_count: ts?.wireMessages.length ?? 0,
      pinned: ts?.pinned ?? false,
      archived: ts?.archived ?? false,
      worktree_path: ts?.worktreePath ?? null,
      branch: ts?.branch ?? null,
    };
  }

  private upsertProjectSession(
    projectId: string,
    summary: SessionSummary,
    opts?: { preserveLocalTitle?: boolean },
  ) {
    const list = this.projectSessions[projectId] ?? [];
    const idx = list.findIndex((s) => s.session_id === summary.session_id);
    const existing = idx >= 0 ? list[idx] : undefined;
    const ts = this.threadMap.get(threadKey(projectId, summary.session_id));
    const localTitle = existing?.title || ts?.title || '';
    const mergedTitle =
      summary.title || (opts?.preserveLocalTitle ? localTitle : '');
    const mergedUpdatedAt =
      existing && existing.updated_at > summary.updated_at
        ? existing.updated_at
        : summary.updated_at;
    const merged: SessionSummary = {
      ...existing,
      ...summary,
      title: mergedTitle,
      updated_at: mergedUpdatedAt,
    };
    const next =
      idx >= 0
        ? list.map((s, i) => (i === idx ? merged : s))
        : [merged, ...list];
    this.projectSessions = { ...this.projectSessions, [projectId]: next };
  }

  private ensureThreadInProjectSessions(
    projectId: string,
    thread: ThreadStore,
    opts?: { touchUpdatedAt?: boolean },
  ) {
    const key = threadKey(projectId, thread.id);
    const list = this.projectSessions[projectId] ?? [];
    const existing = list.find((s) => s.session_id === thread.id);
    const now = new Date().toISOString();
    const base = existing ?? this.makeLocalSessionSummary(projectId, thread.id);
    const nextTitle = base.title || thread.title || '';
    const nextUpdatedAt = opts?.touchUpdatedAt ? now : base.updated_at;
    if (existing && base.title === nextTitle && base.updated_at === nextUpdatedAt) {
      return;
    }
    const updated: SessionSummary = {
      ...base,
      title: nextTitle,
      updated_at: nextUpdatedAt,
      message_count: Math.max(base.message_count, thread.wireMessages.length),
    };
    if (this.pendingSessionCreates.has(key)) {
      this.pendingSessionCreates.set(key, updated);
    }
    if (this.localFallbackSessions.has(key)) {
      this.localFallbackSessions.set(key, updated);
    }
    this.upsertProjectSession(projectId, updated, { preserveLocalTitle: true });
  }

  private removeProjectSessionLocal(projectId: string, sessionId: string) {
    const key = threadKey(projectId, sessionId);
    this.pendingSessionCreates.delete(key);
    this.localFallbackSessions.delete(key);
    const list = this.projectSessions[projectId];
    if (!list) return;
    const filtered = list.filter((s) => s.session_id !== sessionId);
    if (filtered.length !== list.length) {
      this.projectSessions = { ...this.projectSessions, [projectId]: filtered };
    }
  }

  private resetToBlankThread(projectId: string): string {
    const projectChanged = projectId !== this.activeProjectId;
    if (projectChanged) {
      void this.loadActiveCustomizations(projectId);
    }
    this.clearHydrationRetryTimer();
    const newId = makeId('thread');
    this.activeProjectId = projectId;
    this.activeThreadId = newId;
    clientPerf.setForeground(this.reqOptsFor(projectId).baseUrl ?? '', newId);
    const ts = this.ensureThread(projectId, newId);
    ts.hydrated = true;
    persistLastRoute(projectId, newId);
    this.pushLocationHash(projectId, newId);
    if (projectChanged && this.hasConnectedOnce && this.connected) {
      this.startMultiplexedStream(projectId);
    }
    this.versionCounter++;
    this.syncDocumentTitle();
    return newId;
  }

  async refreshSessions(query?: string) {
    await this.refreshSessionsForProject(this.activeProjectId, query);
  }

  async refreshSessionsForProject(projectId: string, query?: string) {
    if (projectId === this.activeProjectId) this.sessionsLoading = true;
    try {
      const list = await fetchSessions(this.reqOptsFor(projectId), {
        query,
        includeArchived: true,
        limit: 80,
      });
      const needle = query?.trim().toLowerCase() ?? '';
      const matchesQuery = (s: SessionSummary) => {
        if (!needle) return true;
        const hay = `${s.title || 'New thread'} ${s.session_id} ${s.model ?? ''} ${s.branch ?? ''}`.toLowerCase();
        return hay.includes(needle);
      };
      const merged = list.map((s) => {
        const key = threadKey(projectId, s.session_id);
        this.localFallbackSessions.delete(key);
        const ts = this.threadMap.get(key);
        if (!s.title && ts?.title) {
          return { ...s, title: ts.title };
        }
        return s;
      });
      const seen = new Set(merged.map((s) => s.session_id));
      const prefix = threadKey(projectId, '');

      for (const map of [this.pendingSessionCreates, this.localFallbackSessions]) {
        for (const [key, summary] of map) {
          if (!key.startsWith(prefix)) continue;
          if (seen.has(summary.session_id)) continue;
          if (!matchesQuery(summary)) continue;
          merged.unshift(summary);
          seen.add(summary.session_id);
        }
      }
      for (const [key, ts] of this.threadMap) {
        if (!key.startsWith(prefix) || !ts.isRunning || seen.has(ts.id)) continue;
        const existing = (this.projectSessions[projectId] ?? []).find((s) => s.session_id === ts.id);
        const summary = existing ?? this.makeLocalSessionSummary(projectId, ts.id);
        if (!matchesQuery(summary)) continue;
        merged.unshift(summary);
        seen.add(ts.id);
      }

      this.projectSessions = { ...this.projectSessions, [projectId]: merged };
    } catch (err) {
      if (err instanceof UnauthorizedError) this.authRequired = true;
    } finally {
      if (projectId === this.activeProjectId) this.sessionsLoading = false;
    }
  }

  async refreshModels(projectId = this.activeProjectId) {
    this.modelsLoading = true;
    try {
      if (this.hubEnabled && this.projectHealth[projectId]?.workerStatus === 'stopped') {
        if (!await this.connectProject(projectId, { wake: true })) return;
      }
      const data = await fetchModels(this.reqOptsFor(projectId));
      this.projectModels = { ...this.projectModels, [projectId]: data.models };
      const health = this.projectHealth[projectId];
      if (health && data.active) {
        this.projectHealth = {
          ...this.projectHealth,
          [projectId]: {
            ...health,
            model: data.active,
            modelDisplayName: data.activeDisplayName ?? health.modelDisplayName,
          },
        };
      }
    } catch (err) {
      if (err instanceof UnauthorizedError) this.authRequired = true;
    } finally {
      this.modelsLoading = false;
    }
  }

  async refreshWorkspaceFiles(query?: string, projectId = this.activeProjectId) {
    try {
      const threadId = projectId === this.activeProjectId ? this.activeThreadId : undefined;
      if (projectId === SCRATCH_PROJECT_ID && threadId === undefined) return;
      const files = await fetchWorkspaceFiles(this.reqOptsFor(projectId), { query, limit: 250, threadId });
      if (threadId !== undefined && (projectId !== this.activeProjectId || threadId !== this.activeThreadId)) return;
      const key = projectId === SCRATCH_PROJECT_ID && threadId ? threadKey(projectId, threadId) : projectId;
      this.projectFiles = { ...this.projectFiles, [key]: files };
    } catch (err) {
      if (err instanceof UnauthorizedError) this.authRequired = true;
    }
  }

  /** Re-read the thread from the server. Returns false when no snapshot was available. */
  async hydrateThread(projectId: string, threadId: string): Promise<boolean> {
    const thread = this.ensureThread(projectId, threadId);
    try {
      await thread.hydrate(
        this.fetchWithTimeout(async (signal) => {
          const snapshot = await fetchThreadSnapshot(this.reqOptsFor(projectId), threadId, signal);
          if (snapshot.summary) this.upsertProjectSession(projectId, snapshot.summary);
          return snapshot;
        }),
      );
      this.syncThreadStatus(projectId, threadId, thread.status);
      return true;
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return false;
      }
      // If an unhydrated active thread stalled or could not reach the server, surface a clear
      // disconnected/retrying state instead of leaving a misleading empty "Getting started" screen.
      if (
        this.hasConnectedOnce &&
        projectId === this.activeProjectId &&
        threadId === this.activeThreadId &&
        !thread.hydrated
      ) {
        const offline = isBrowserOffline();
        this.connected = false;
        this.connectionStatus = offline ? 'offline' : 'reconnecting';
        this.connectionError = offline
          ? 'Offline — waiting for network connection.'
          : err instanceof Error && err.name === 'AbortError'
            ? 'Timed out loading thread (too many open tabs or server busy) — retrying…'
            : 'Could not load thread — retrying…';
        this.scheduleHydrationRetry(projectId, threadId);
      }
      return false;
    }
  }

  private async loadActiveCustomizations(projectId: string, force = false): Promise<void> {
    try {
      await this.customizations.loadForProject(projectId, this.reqOptsFor(projectId), { force });
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
      }
    }
  }

  async selectThread(projectId: string, threadId: string): Promise<void> {
    const projectChanged = projectId !== this.activeProjectId;
    this.clearHydrationRetryTimer();
    if (projectChanged) {
      void this.loadActiveCustomizations(projectId);
    }
    if (this.hubEnabled && (!this.projectHealth[projectId] || this.projectHealth[projectId]?.workerStatus === 'stopped')) {
      await this.connectProject(projectId, { wake: true });
    }
    this.activeProjectId = projectId;
    this.activeThreadId = threadId;
    void this.refreshWorkspaceFiles();
    persistLastRoute(projectId, threadId);
    clientPerf.setForeground(this.reqOptsFor(projectId).baseUrl ?? '', threadId);
    const thread = this.ensureThread(projectId, threadId);
    if (!thread.title) {
      const summary = (this.projectSessions[projectId] ?? []).find((s) => s.session_id === threadId);
      if (summary?.title) thread.title = summary.title;
    }
    thread.unread = false;
    if (this.keepUnreadKey !== threadKey(projectId, threadId)) this.keepUnreadKey = null;
    this.pushLocationHash(projectId, threadId);
    this.versionCounter++;

    this.stageFocusedId = null;
    this.stageUserCollapsed = false;
    this.stageMobileTab = 'chat';
    if (!thread.hydrated) {
      await this.hydrateThread(projectId, threadId);
      this.versionCounter++;
    }
    if (projectChanged && this.hasConnectedOnce && this.connected) {
      this.startMultiplexedStream(projectId);
    }
    this.stageOpen = thread.canvasTiles.length > 0;
    thread.canvasUnreadCount = 0;
    this.syncDocumentTitle();
  }

  async startNewThreadInProject(projectId: string): Promise<string> {
    const projectChanged = projectId !== this.activeProjectId;
    this.clearHydrationRetryTimer();
    if (projectChanged) {
      void this.loadActiveCustomizations(projectId);
    }
    const newId = makeId('thread');
    const key = threadKey(projectId, newId);
    this.ensureProjectExpanded(projectId);
    this.activeProjectId = projectId;
    this.activeThreadId = newId;
    if (projectId === SCRATCH_PROJECT_ID) void this.loadChatAgentChoices();
    persistLastRoute(projectId, newId);
    clientPerf.setForeground(this.reqOptsFor(projectId).baseUrl ?? '', newId);
    const ts = this.ensureThread(projectId, newId);
    ts.hydrated = true;
    this.stageOpen = false;
    this.stageUserCollapsed = false;
    this.stageFocusedId = null;
    this.stageMobileTab = 'chat';
    const optimistic = this.makeLocalSessionSummary(projectId, newId);
    this.pendingSessionCreates.set(key, optimistic);
    this.upsertProjectSession(projectId, optimistic);
    this.pushLocationHash(projectId, newId);
    if (projectChanged && this.hasConnectedOnce && this.connected) {
      this.startMultiplexedStream(projectId);
    }
    this.versionCounter++;
    this.syncDocumentTitle();
    this.announce(`Started new thread in ${this.workspaceName}`);

    const persistPromise = (async () => {
      try {
        if (!this.projectHealth[projectId] && this.hubEnabled) {
          const ok = await this.connectProject(projectId, { wake: true });
          if (!ok) {
            const latest = this.pendingSessionCreates.get(key);
            if (latest) this.localFallbackSessions.set(key, latest);
            return;
          }
        }
        if (!this.pendingSessionCreates.has(key)) return;
        const created = await createSession(this.reqOptsFor(projectId), {
          sessionId: newId,
          ...(projectId === SCRATCH_PROJECT_ID ? { agent: this.lastChatAgent } : {}),
        });
        if (!this.pendingSessionCreates.has(key)) return;
        if (created) {
          this.upsertProjectSession(projectId, created, { preserveLocalTitle: true });
          if (projectId === SCRATCH_PROJECT_ID && this.activeProjectId === projectId && this.activeThreadId === newId) {
            void this.refreshWorkspaceFiles();
          }
        } else {
          const latest = this.pendingSessionCreates.get(key) ?? optimistic;
          this.localFallbackSessions.set(key, latest);
        }
      } catch (err) {
        if (err instanceof UnauthorizedError) {
          this.authRequired = true;
        } else {
          const latest = this.pendingSessionCreates.get(key);
          if (latest) this.localFallbackSessions.set(key, latest);
        }
      } finally {
        this.pendingSessionCreates.delete(key);
        this.pendingCreatePromises.delete(key);
      }
    })();
    this.pendingCreatePromises.set(key, persistPromise);
    await persistPromise;
    return newId;
  }

  async startQuickWork(initialPrompt?: string): Promise<void> {
    const targetProject = this.hubEnabled ? SCRATCH_PROJECT_ID : this.activeProjectId;
    const newId = await this.startNewThreadInProject(targetProject);
    if (
      initialPrompt &&
      initialPrompt.trim() &&
      this.activeProjectId === targetProject &&
      this.activeThreadId === newId
    ) {
      await this.sendPrompt(initialPrompt.trim());
    }
  }

  newSession() {
    void this.startNewThreadInProject(this.activeProjectId);
  }

  async openSession(sessionId: string, projectId = this.activeProjectId) {
    await this.selectThread(projectId, sessionId);
    const title = this.activeThread.title || 'New thread';
    this.announce(`Opened thread ${title}`);
  }

  async renameSession(sessionId: string, title: string, projectId = this.activeProjectId) {
    const cleaned = title.trim();
    if (!cleaned) return;
    try {
      await this.pendingCreatePromises.get(threadKey(projectId, sessionId));
      const updated = await patchSession(this.reqOptsFor(projectId), sessionId, { title: cleaned });
      const ts = this.threadMap.get(threadKey(projectId, sessionId));
      if (ts) ts.title = updated.title;
      await this.refreshSessionsForProject(projectId);
      this.syncDocumentTitle();
      this.announce(`Renamed to “${updated.title}”`);
    } catch (err) {
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async togglePinSession(sessionId: string, projectId = this.activeProjectId) {
    const list = this.projectSessions[projectId] ?? [];
    const current = list.find((s) => s.session_id === sessionId);
    const nextPinned = !current?.pinned;
    try {
      await this.pendingCreatePromises.get(threadKey(projectId, sessionId));
      const updated = await patchSession(this.reqOptsFor(projectId), sessionId, { pinned: nextPinned });
      const ts = this.threadMap.get(threadKey(projectId, sessionId));
      if (ts) ts.pinned = Boolean(updated.pinned);
      await this.refreshSessionsForProject(projectId);
      this.announce(nextPinned ? 'Pinned thread' : 'Unpinned thread');
    } catch (err) {
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async toggleArchiveSession(sessionId: string, projectId = this.activeProjectId) {
    const list = this.projectSessions[projectId] ?? [];
    const current = list.find((s) => s.session_id === sessionId);
    const nextArchived = !current?.archived;
    try {
      await this.pendingCreatePromises.get(threadKey(projectId, sessionId));
      const updated = await patchSession(this.reqOptsFor(projectId), sessionId, {
        archived: nextArchived,
      });
      const ts = this.threadMap.get(threadKey(projectId, sessionId));
      if (ts) ts.archived = Boolean(updated.archived);
      await this.refreshSessionsForProject(projectId);
      this.announce(nextArchived ? 'Archived thread' : 'Restored thread');
    } catch (err) {
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  // ── Thread lifecycle: settle, snooze, unread ──────────────────────────

  /** Project ids in the order the sidebar lists them (Scratch first). */
  get sidebarProjectIds(): string[] {
    const isScratch = (p: ProjectInfo) => p.is_scratch || p.id === SCRATCH_PROJECT_ID;
    return [
      ...this.projects.filter((p) => this.hubEnabled && isScratch(p)),
      ...this.projects.filter((p) => !isScratch(p)),
    ].map((p) => p.id);
  }

  sessionSummary(projectId: string, sessionId: string): SessionSummary | undefined {
    return (this.projectSessions[projectId] ?? []).find((s) => s.session_id === sessionId);
  }

  setSidebarLayout(layout: SidebarLayout) {
    this.sidebarLayout = layout;
    try {
      localStorage.setItem(SIDEBAR_LAYOUT_STORAGE_KEY, layout);
    } catch {
      // ignore
    }
  }

  getThreadRunStartedAt(projectId: string, threadId: string): string | null {
    return this.threadRunStartedMap[threadKey(projectId, threadId)] ?? null;
  }

  setAutoSettleDays(days: number | null) {
    this.autoSettleDays = days;
    try {
      localStorage.setItem(AUTO_SETTLE_STORAGE_KEY, days === null ? 'off' : String(days));
    } catch {
      // ignore
    }
  }

  /** Keep `lifecycleNow` fresh: every minute, and exactly when the next snooze ends. */
  startLifecycleClock(): () => void {
    const schedule = () => {
      const now = Date.now();
      const all = Object.values(this.projectSessions).flat();
      const deadline = nextLifecycleDeadline(all, now);
      const delay = Math.min(60_000, deadline === null ? 60_000 : Math.max(250, deadline - now + 50));
      this.lifecycleClockTimer = setTimeout(() => {
        this.lifecycleNow = Date.now();
        schedule();
      }, delay);
    };
    schedule();
    return () => {
      if (this.lifecycleClockTimer !== null) clearTimeout(this.lifecycleClockTimer);
      this.lifecycleClockTimer = null;
    };
  }

  private offerLifecycleUndo(label: string, run: () => void) {
    if (this.lifecycleUndoTimer !== null) clearTimeout(this.lifecycleUndoTimer);
    const id = ++this.lifecycleUndoSeq;
    this.lifecycleUndo = { id, label, run };
    this.lifecycleUndoTimer = setTimeout(() => {
      if (this.lifecycleUndo?.id === id) this.lifecycleUndo = null;
    }, LIFECYCLE_UNDO_MS);
  }

  runLifecycleUndo() {
    const pending = this.lifecycleUndo;
    this.lifecycleUndo = null;
    pending?.run();
  }

  /** Apply a lifecycle change locally at once, then persist it; a failure reloads the truth. */
  private async patchLifecycle(
    projectId: string,
    sessionId: string,
    optimistic: Partial<SessionSummary>,
    patch: Parameters<typeof patchSession>[2],
  ): Promise<boolean> {
    const current = this.sessionSummary(projectId, sessionId);
    if (current) this.upsertProjectSession(projectId, { ...current, ...optimistic }, { preserveLocalTitle: true });
    this.lifecycleNow = Date.now();
    try {
      await this.pendingCreatePromises.get(threadKey(projectId, sessionId));
      const updated = await patchSession(this.reqOptsFor(projectId), sessionId, patch);
      this.upsertProjectSession(projectId, updated, { preserveLocalTitle: true });
      return true;
    } catch (err) {
      if (err instanceof UnauthorizedError) this.authRequired = true;
      else this.showToast(err instanceof Error ? err.message : String(err), 'error');
      void this.refreshSessionsForProject(projectId);
      return false;
    }
  }

  /** When the open thread is about to leave the inbox, move on to the next one below it. */
  private advanceFromLeavingThread(projectId: string, sessionId: string) {
    if (projectId !== this.activeProjectId || sessionId !== this.activeThreadId) return;
    const projectIds = this.sidebarProjectIds;
    const model = buildSidebarModel({
      projectIds,
      projectSessions: this.projectSessions,
      getStatus: (pid, tid) => this.getThreadStatus(pid, tid),
      nowMs: Date.now(),
      autoSettleDays: this.autoSettleDays,
      layout: this.sidebarLayout,
    });
    const next = nextThreadKey(
      inboxOrder(model, projectIds, this.sidebarLayout),
      threadKey(projectId, sessionId),
    );
    if (next === null) {
      void this.startNewThreadInProject(projectId);
      return;
    }
    const sep = next.indexOf(':');
    void this.selectThread(next.slice(0, sep), next.slice(sep + 1));
  }

  async settleThread(sessionId: string, projectId = this.activeProjectId) {
    const before = this.sessionSummary(projectId, sessionId);
    // Leave first, while the thread still has its place in the list to step on from.
    this.advanceFromLeavingThread(projectId, sessionId);
    const now = new Date().toISOString();
    const ok = await this.patchLifecycle(
      projectId,
      sessionId,
      { settled: true, settled_at: before?.settled_at ?? now, snoozed_until: null, last_visited_at: now },
      { settled: true },
    );
    if (!ok) return;
    this.announce('Thread settled');
    this.offerLifecycleUndo('Settled', () => {
      const until = before?.snoozed_until ?? null;
      if (until && Date.parse(until) > Date.now()) void this.snoozeThread(sessionId, until, projectId, { quiet: true });
      else void this.unsettleThread(sessionId, projectId);
    });
  }

  async unsettleThread(sessionId: string, projectId = this.activeProjectId) {
    const now = new Date().toISOString();
    const ok = await this.patchLifecycle(
      projectId,
      sessionId,
      { settled: false, settled_at: null, unsettled_at: now },
      { settled: false },
    );
    if (ok) this.announce('Thread back in the inbox');
  }

  async snoozeThread(
    sessionId: string,
    until: string,
    projectId = this.activeProjectId,
    opts?: { quiet?: boolean },
  ) {
    const before = this.sessionSummary(projectId, sessionId);
    if (!opts?.quiet) this.advanceFromLeavingThread(projectId, sessionId);
    const ok = await this.patchLifecycle(
      projectId,
      sessionId,
      { snoozed_until: until, settled: false, settled_at: null, last_visited_at: new Date().toISOString() },
      { snoozed_until: until },
    );
    if (!ok || opts?.quiet) return;
    this.announce('Thread snoozed');
    this.offerLifecycleUndo('Snoozed', () => {
      if (before?.settled) void this.settleThread(sessionId, projectId);
      else void this.wakeThread(sessionId, projectId);
    });
  }

  async wakeThread(sessionId: string, projectId = this.activeProjectId) {
    const ok = await this.patchLifecycle(projectId, sessionId, { snoozed_until: null }, { snoozed_until: null });
    if (ok) this.announce('Thread woken');
  }

  async markThreadUnread(sessionId: string, projectId = this.activeProjectId) {
    const key = threadKey(projectId, sessionId);
    if (projectId === this.activeProjectId && sessionId === this.activeThreadId) this.keepUnreadKey = key;
    await this.patchLifecycle(projectId, sessionId, { last_visited_at: null }, { unread: true });
  }

  /** Record that the user has seen a thread's latest result (clears Done / Failed / Woke). */
  async markThreadVisited(sessionId: string, projectId = this.activeProjectId) {
    const key = threadKey(projectId, sessionId);
    const summary = this.sessionSummary(projectId, sessionId);
    if (!summary || this.visitInFlight.has(key)) return;
    if (!hasUnseenCompletion(summary) && wokeAt(summary, Date.now()) === null) return;
    if (this.pendingSessionCreates.has(key) || this.localFallbackSessions.has(key)) return;
    this.visitInFlight.add(key);
    try {
      await this.patchLifecycle(
        projectId,
        sessionId,
        { last_visited_at: new Date().toISOString() },
        { visited: true },
      );
    } finally {
      this.visitInFlight.delete(key);
    }
  }

  /** The open thread counts as seen while the page is visible and focused. */
  syncActiveThreadVisit() {
    if (typeof document === 'undefined') return;
    if (document.visibilityState !== 'visible' || !document.hasFocus()) return;
    const projectId = this.activeProjectId;
    const sessionId = this.activeThreadId;
    if (this.keepUnreadKey === threadKey(projectId, sessionId)) return;
    if (this.getThreadStatus(projectId, sessionId) === 'running') return;
    void this.markThreadVisited(sessionId, projectId);
  }

  async removeSession(sessionId: string, projectId = this.activeProjectId) {
    const key = threadKey(projectId, sessionId);
    const hadLocal =
      this.pendingSessionCreates.has(key) || this.localFallbackSessions.has(key);
    this.removeProjectSessionLocal(projectId, sessionId);
    try {
      await this.pendingCreatePromises.get(key);
      const res = await deleteSession(this.reqOptsFor(projectId), sessionId);
      if (!res.ok && !(res.status === 404 && hadLocal)) {
        await this.refreshSessionsForProject(projectId);
        this.showToast(res.detail || `Could not delete thread (HTTP ${res.status})`, 'error');
        return;
      }
      this.threadMap.delete(key);
      this.clearPersistedDraft(projectId, sessionId);
      const nextStatus = { ...this.threadStatusMap };
      delete nextStatus[key];
      this.threadStatusMap = nextStatus;

      if (projectId === this.activeProjectId && sessionId === this.activeThreadId) {
        this.resetToBlankThread(projectId);
      }
      await this.refreshSessionsForProject(projectId);
      this.announce('Thread deleted');
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      await this.refreshSessionsForProject(projectId);
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async forkActiveSession(turnIndex?: number | null) {
    const projectId = this.activeProjectId;
    const thread = this.activeThread;
    if (thread.isRunning) {
      this.showToast('Wait for the active run to finish before forking', 'warning');
      return;
    }
    try {
      const data = await forkSession(
        this.reqOptsFor(projectId),
        thread.id,
        undefined,
        turnIndex,
      );
      await this.refreshSessionsForProject(projectId);
      await this.selectThread(projectId, data.summary.session_id);
      this.announce(`Forked thread “${data.summary.title}”`);
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async compactActiveThread(focus?: string | null) {
    const projectId = this.activeProjectId;
    const thread = this.activeThread;
    if (thread.isRunning) {
      this.showToast('Cannot compact while a turn is running', 'warning');
      return;
    }
    try {
      const data = await compactThread(this.reqOptsFor(projectId), thread.id, focus);
      await this.hydrateThread(projectId, thread.id);
      this.versionCounter++;
      const r = data.result;
      const noticeText = r.compacted
        ? `Compacted ${r.before_messages} → ${r.after_messages} msgs (~${r.before_tokens} → ~${r.after_tokens} tok)`
        : 'History already compact';
      thread.items.push({
        kind: 'notice',
        id: makeId('notice'),
        text: noticeText,
        level: 'info',
        category: 'system',
      });
      this.announce(noticeText);
    } catch (err) {
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async exportActiveThread(format: 'html' | 'jsonl' = 'html') {
    const projectId = this.activeProjectId;
    const thread = this.activeThread;
    try {
      const { blob, filename } = await exportThreadBlob(
        this.reqOptsFor(projectId),
        thread.id,
        format,
      );
      if (typeof document !== 'undefined') {
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
      }
      this.showToast(`Exported ${filename}`, 'info');
    } catch (err) {
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async isolateActiveThreadWorktree(branch?: string | null) {
    const projectId = this.activeProjectId;
    const thread = this.activeThread;
    if (this.projectMode === 'chat') {
      this.showToast('Git worktrees are only supported in code projects', 'warning');
      return;
    }
    try {
      const info = await createThreadWorktree(this.reqOptsFor(projectId), thread.id, branch);
      thread.worktreePath = info.worktree_path;
      thread.branch = info.branch;
      this.versionCounter++;
      await this.refreshSessionsForProject(projectId);
      this.announce(`Isolated thread in worktree (${info.branch})`);
    } catch (err) {
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  // ── Per-thread model, effort, permission mode ─────────────────────────

  async selectModel(modelRef: string): Promise<boolean> {
    const projectId = this.activeProjectId;
    const thread = this.activeThread;
    try {
      const data = await switchModel(this.reqOptsFor(projectId), modelRef);
      thread.modelLabel = data.model;
      thread.modelDisplayName = data.modelDisplayName ?? null;
      if (data.reasoningEffort !== undefined) thread.reasoningEffort = data.reasoningEffort ?? null;
      thread.contextWindow = data.contextWindow;
      const health = this.projectHealth[projectId];
      if (health) {
        this.projectHealth = {
          ...this.projectHealth,
          [projectId]: {
            ...health,
            model: data.model,
            modelDisplayName: data.modelDisplayName ?? health.modelDisplayName,
            contextWindow: data.contextWindow,
          },
        };
      }
      this.versionCounter++;
      this.announce(`Switched model to ${formatPrettyModel(data.model, data.modelDisplayName)}`);
      return true;
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return false;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
      return false;
    }
  }

  async selectReasoningEffort(effort: ReasoningEffort | null): Promise<boolean> {
    const projectId = this.activeProjectId;
    const thread = this.activeThread;
    try {
      const data = await setReasoningEffort(this.reqOptsFor(projectId), effort);
      thread.reasoningEffort = data.reasoningEffort;
      const health = this.projectHealth[projectId];
      if (health) {
        this.projectHealth = {
          ...this.projectHealth,
          [projectId]: { ...health, reasoningEffort: data.reasoningEffort },
        };
      }
      this.versionCounter++;
      this.announce(`Reasoning effort: ${formatEffortLabel(data.reasoningEffort)}`);
      return true;
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return false;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
      return false;
    }
  }

  async cycleReasoningEffort() {
    const current = this.reasoningEffort;
    const idx = EFFORT_CYCLE.indexOf(current);
    const next = EFFORT_CYCLE[(idx + 1) % EFFORT_CYCLE.length];
    await this.selectReasoningEffort(next);
  }

  async selectPermissionMode(mode: PermissionMode): Promise<boolean> {
    const projectId = this.activeProjectId;
    const thread = this.activeThread;
    try {
      const data = await setPermissionMode(this.reqOptsFor(projectId), mode);
      thread.permissionMode = data.permissionMode;
      const health = this.projectHealth[projectId];
      if (health) {
        this.projectHealth = {
          ...this.projectHealth,
          [projectId]: { ...health, permissionMode: data.permissionMode },
        };
      }
      this.versionCounter++;
      this.announce(`Permissions: ${formatPermissionMode(data.permissionMode)}`);
      return true;
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return false;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
      return false;
    }
  }

  // Compatibility aliases used across existing components
  loadModels(projectId = this.activeProjectId) {
    return this.refreshModels(projectId);
  }

  submitInput(
    text: string,
    queueMode: 'steer' | 'followUp' = 'steer',
    contentParts?: UserContentPart[],
    attachments?: UserAttachmentPreview[],
  ) {
    return this.sendPrompt(text, queueMode, contentParts, attachments);
  }

  cancelRun() {
    return this.cancelActiveRun();
  }

  createFork(turnIndex?: number | null) {
    return this.forkActiveSession(turnIndex);
  }

  setReasoningEffort(effort: ReasoningEffort | null) {
    return this.selectReasoningEffort(effort);
  }

  setPermissionMode(mode: PermissionMode) {
    return this.selectPermissionMode(mode);
  }

  submitInterruptDecisions(decisions: InterruptDecision[]) {
    return this.resolveInterrupts(decisions);
  }

  answerAskUser(
    requestId: string,
    answers: Record<string, string[]>,
    customAnswers: Record<string, string>,
    cancelled = false,
  ) {
    if (requestId === this.pendingAskUser?.request_id) {
      return this.submitAskUser(answers, customAnswers, cancelled);
    }
  }

  private applyExtensionsMutation(projectId: string, data: ExtensionsMutationResponse) {
    if (data.extensions) {
      this.projectExtensions = {
        ...this.projectExtensions,
        [projectId]: data.extensions,
      };
    }
    const health = this.projectHealth[projectId];
    if (health) {
      const reload = data.reload;
      this.projectHealth = {
        ...this.projectHealth,
        [projectId]: {
          ...health,
          plugins: Array.isArray(reload?.plugins) ? reload.plugins : health.plugins,
          pluginErrors: Array.isArray(reload?.errors)
            ? reload.errors
            : data.extensions?.pluginErrors ?? health.pluginErrors,
          untrustedWorkspace:
            typeof reload?.untrusted_workspace === 'boolean'
              ? reload.untrusted_workspace
              : data.extensions
                ? !data.extensions.trusted && data.extensions.untrustedItems.length > 0
                : health.untrustedWorkspace,
          untrustedItems: Array.isArray(reload?.untrusted_items)
            ? reload.untrusted_items
            : data.extensions?.untrustedItems ?? health.untrustedItems,
          commands: Array.isArray(data.commands) ? data.commands : health.commands,
          statusChips: Array.isArray(data.statusChips) ? data.statusChips : health.statusChips,
        },
      };
    }
  }

  async loadExtensionsSnapshot(projectId = this.activeProjectId): Promise<void> {
    if (!this.connected && this.authRequired) return;
    this.extensionsLoading = true;
    this.extensionsError = null;
    try {
      const snap = await fetchExtensions(this.reqOptsFor(projectId));
      this.projectExtensions = {
        ...this.projectExtensions,
        [projectId]: snap,
      };
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      this.extensionsError = err instanceof Error ? err.message : String(err);
    } finally {
      this.extensionsLoading = false;
    }
  }

  async togglePluginEnabled(
    name: string,
    enabled: boolean,
    scope: 'user' | 'workspace' = 'user',
  ): Promise<void> {
    const projectId = this.activeProjectId;
    this.extensionsBusyKey = `plugin:${name}`;
    try {
      const data = await setPluginEnabled(this.reqOptsFor(projectId), name, enabled, scope);
      this.applyExtensionsMutation(projectId, data);
      await this.loadActiveCustomizations(projectId, true);
      if (data.warning) {
        this.showToast(data.warning, 'warning');
      } else {
        this.showToast(
          `${enabled ? 'Enabled' : 'Disabled'} plugin ${name}`,
          'info',
        );
      }
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      if (this.extensionsBusyKey === `plugin:${name}`) this.extensionsBusyKey = null;
    }
  }

  async toggleMcpServerEnabled(
    name: string,
    enabled: boolean,
    scope?: 'user' | 'workspace',
  ): Promise<void> {
    const projectId = this.activeProjectId;
    this.extensionsBusyKey = `mcp:${name}`;
    try {
      const data = await setMcpServerEnabled(this.reqOptsFor(projectId), name, enabled, scope);
      this.applyExtensionsMutation(projectId, data);
      this.showToast(
        `${enabled ? 'Enabled' : 'Disabled'} MCP server ${name}`,
        'info',
      );
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      if (this.extensionsBusyKey === `mcp:${name}`) this.extensionsBusyKey = null;
    }
  }

  async connectMcp(name: string, reconnect = false): Promise<void> {
    const projectId = this.activeProjectId;
    const key = `mcp-connect:${name}`;
    this.extensionsBusyKey = key;
    try {
      const data = await connectMcpServer(this.reqOptsFor(projectId), name, reconnect);
      this.applyExtensionsMutation(projectId, data);
      if (data.ok) {
        this.showToast(
          `${reconnect ? 'Reconnected' : 'Connected'} MCP server ${name}`,
          'info',
        );
      } else {
        this.showToast(data.error || `Failed to connect to ${name}`, 'error');
      }
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      if (this.extensionsBusyKey === key) this.extensionsBusyKey = null;
    }
  }

  async reconnectAllMcp(): Promise<void> {
    const projectId = this.activeProjectId;
    this.extensionsBusyKey = 'mcp:reconnect-all';
    try {
      const data = await reconnectAllMcpServers(this.reqOptsFor(projectId));
      this.applyExtensionsMutation(projectId, data);
      this.showToast(
        data.ok ? 'Reconnected MCP servers' : 'Some MCP servers failed to reconnect',
        data.ok ? 'info' : 'warning',
      );
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      if (this.extensionsBusyKey === 'mcp:reconnect-all') this.extensionsBusyKey = null;
    }
  }

  async trustActiveWorkspace(scope: 'workspace' | 'mcp' = 'workspace'): Promise<void> {
    const projectId = this.activeProjectId;
    this.extensionsBusyKey = 'trust';
    try {
      const data = await approveWorkspaceTrust(this.reqOptsFor(projectId), scope);
      this.applyExtensionsMutation(projectId, data);
      await this.loadActiveCustomizations(projectId, true);
      this.showToast(
        scope === 'mcp' ? 'Approved workspace .mcp.json' : 'Workspace trusted and reloaded',
        'info',
      );
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      if (this.extensionsBusyKey === 'trust') this.extensionsBusyKey = null;
    }
  }

  async revokeActiveWorkspaceTrust(): Promise<void> {
    const projectId = this.activeProjectId;
    this.extensionsBusyKey = 'trust';
    try {
      const data = await revokeWorkspaceTrust(this.reqOptsFor(projectId));
      this.applyExtensionsMutation(projectId, data);
      await this.loadActiveCustomizations(projectId, true);
      this.showToast('Revoked workspace trust', 'info');
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      if (this.extensionsBusyKey === 'trust') this.extensionsBusyKey = null;
    }
  }

  async reloadServerPlugins() {
    const projectId = this.activeProjectId;
    this.extensionsBusyKey = 'reload';
    try {
      const data = await reloadPlugins(this.reqOptsFor(projectId));
      const health = this.projectHealth[projectId];
      if (health) {
        this.projectHealth = {
          ...this.projectHealth,
          [projectId]: {
            ...health,
            plugins: Array.isArray(data.plugins) ? (data.plugins as PluginSummary[]) : health.plugins,
            pluginErrors: Array.isArray(data.errors) ? (data.errors as PluginLoadError[]) : health.pluginErrors,
            untrustedWorkspace:
              typeof data.untrusted_workspace === 'boolean'
                ? data.untrusted_workspace
                : health.untrustedWorkspace,
            untrustedItems: Array.isArray(data.untrusted_items)
              ? (data.untrusted_items as string[])
              : health.untrustedItems,
            commands: Array.isArray(data.commands) ? (data.commands as CommandSpec[]) : health.commands,
            statusChips: Array.isArray(data.statusChips) ? (data.statusChips as StatusChip[]) : health.statusChips,
          },
        };
      }
      if (data.extensions && typeof data.extensions === 'object') {
        this.projectExtensions = {
          ...this.projectExtensions,
          [projectId]: data.extensions as ExtensionsSnapshot,
        };
      }
      await this.loadActiveCustomizations(projectId, true);
      this.showToast('Reloaded extensions & customizations', 'info');
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      if (this.extensionsBusyKey === 'reload') this.extensionsBusyKey = null;
    }
  }

  // ── Sending prompts, mid-run steering, queue CRUD, cancelling ─────────

  async sendPrompt(
    rawText: string,
    queueMode: 'steer' | 'followUp' = 'steer',
    contentParts?: UserContentPart[],
    attachments?: UserAttachmentPreview[],
  ) {
    const text = rawText.trim();
    const hasContentParts = Boolean(contentParts && contentParts.length > 0);
    if (!text && !hasContentParts) return;

    if (!hasContentParts && text.startsWith('/')) {
      await this.handleSlashCommand(text);
      return;
    }

    const projectId = this.activeProjectId;
    const thread = this.activeThread;
    await this.draftSyncQueue.flush();
    const opts = this.reqOptsFor(projectId);
    const health = this.projectHealth[projectId];

    if (hasContentParts && health && health.workerStatus !== 'stopped' && health.multimodalInput !== true) {
      this.showToast(
        'Connected Ara server needs a restart to accept image/file attachments.',
        'error',
      );
      return;
    }

    // If this thread is ALREADY running, enqueue as mid-run steer (Enter) or follow-up (Alt+Enter)!
    if (thread.isRunning) {
      try {
        const entry = await enqueueThreadPrompt(opts, thread.id, text, queueMode, contentParts);
        this.clearPersistedDraft(projectId, thread.id);
        if (!thread.queue.some((q) => q.id === entry.id)) {
          thread.queue = [...thread.queue, entry];
        }
        this.announce(
          queueMode === 'steer' ? 'Queued steer for next step' : 'Queued follow-up after turn',
        );
      } catch (err) {
        this.showToast(err instanceof Error ? err.message : String(err), 'error');
      }
      return;
    }

    this.clearPersistedDraft(projectId, thread.id);
    persistLastRoute(projectId, thread.id);
    const messageId = thread.appendUserPrompt(
      hasContentParts ? contentParts! : text,
      undefined,
      attachments,
    );
    this.ensureProjectExpanded(projectId);
    this.ensureThreadInProjectSessions(projectId, thread, { touchUpdatedAt: true });
    this.syncDocumentTitle();
    await this.dispatchThreadRun(projectId, thread, opts, {
      ...(hasContentParts ? { content: contentParts } : { prompt: text }),
      messageId,
      queueMode,
    });
  }

  private async dispatchThreadRun(
    projectId: string,
    thread: ThreadStore,
    opts: AGUIRequestOptions,
    payload: {
      prompt?: string;
      content?: UserContentPart[];
      messageId?: string;
      queueMode?: 'steer' | 'followUp';
      resume?: InterruptDecision[];
      a2uiAction?: {
        version: '1.0';
        action: {
          name: string;
          surfaceId: string;
          sourceComponentId: string;
          timestamp: string;
          context: Record<string, unknown>;
          userMessage?: string;
        };
      };
    },
  ): Promise<void> {
    if (this.hubEnabled && this.projectHealth[projectId]?.workerStatus === 'stopped') {
      if (!await this.connectProject(projectId, { wake: true })) return;
    }
    const pendingInterrupts = thread.pendingInterrupts;
    if (payload.resume) thread.pendingInterrupts = [];
    thread.isRunning = true;
    thread.status = 'running';
    thread.runStartedAtMs = Date.now();
    this.syncThreadStatus(projectId, thread.id, 'running');
    this.versionCounter++;
    this.startMultiplexedStream(projectId);

    const runId = clientPerf.newRunId();
    const health = this.projectHealth[projectId];
    const upload = health?.clientPerfVersion === 1;
    const trace = upload || health?.turnTraceContext ? clientPerf.generateTraceContext() : null;
    const traceparent = health?.turnTraceContext ? trace?.traceparent : undefined;
    const baseUrl = opts.baseUrl ?? '';
    this.pendingRunStarts.set(runId, false);
    clientPerf.setForeground(baseUrl, thread.id);
    clientPerf.beginRun(runId, thread.id, baseUrl, opts.token ?? null, upload, trace);

    try {
      const started = await startThreadRun(opts, thread.id, {
        ...payload,
        runId,
        traceparent,
        ...(projectId === SCRATCH_PROJECT_ID ? { agent: this.chatAgentFor(thread.id) } : {}),
        model: thread.modelLabel ?? undefined,
        reasoningEffort: thread.reasoningEffort,
        permissionMode: thread.permissionMode ?? undefined,
      });
      if (!this.pendingRunStarts.get(runId) && thread.isRunning && started.runId) {
        thread.activeRunId = started.runId;
      }
      if (started.queued) {
        clientPerf.cancelRun(runId);
        if (started.entry && !thread.queue.some((q) => q.id === started.entry!.id)) {
          thread.queue = [...thread.queue, started.entry];
        }
        return;
      }
      if (started.runId !== runId) {
        clientPerf.cancelRun(runId);
      }
    } catch (err) {
      if (err instanceof ThreadRunRequestError && (err.status === 404 || err.status === 405)) {
        const accepted = await this.runFallbackDirectStream(projectId, thread, opts, {
          runId,
          traceparent,
          resume: payload.resume,
          ...(payload.a2uiAction ? { a2uiAction: payload.a2uiAction } : {}),
        });
        if (!accepted && payload.resume) this.settleThreadDispatch(projectId, thread, pendingInterrupts);
        return;
      }

      // A transport/response failure may happen after the server committed the run.
      const snapshot = await fetchThreadSnapshot(opts, thread.id).catch(() => null);
      if (this.pendingRunStarts.get(runId) || snapshot?.activeRunId === runId) {
        if (snapshot?.activeRunId === runId && !this.pendingRunStarts.get(runId)) {
          thread.activeRunId = runId;
        }
        return;
      }

      clientPerf.cancelRun(runId);
      if (snapshot?.activeRunId) {
        thread.activeRunId = snapshot.activeRunId;
        thread.isRunning = true;
        thread.status = 'running';
        this.syncThreadStatus(projectId, thread.id, 'running');
      } else {
        this.settleThreadDispatch(projectId, thread, pendingInterrupts);
      }
      this.pushRunError(thread, err);
    } finally {
      this.pendingRunStarts.delete(runId);
    }
  }

  private settleThreadDispatch(
    projectId: string, thread: ThreadStore, pendingInterrupts = thread.pendingInterrupts,
  ): void {
    thread.settle();
    thread.activeRunId = null;
    thread.isRunning = false;
    thread.runStartedAtMs = null;
    thread.pendingInterrupts = pendingInterrupts;
    thread.status = pendingInterrupts.length ? 'needs_approval' : 'idle';
    this.syncThreadStatus(projectId, thread.id, thread.status);
  }

  private pushRunError(thread: ThreadStore, error: unknown): void {
    if (error instanceof UnauthorizedError) this.authRequired = true;
    thread.items.push({
      kind: 'notice',
      id: makeId('notice'),
      text: error instanceof Error ? error.message : String(error),
      level: 'error',
    });
  }

  private async runFallbackDirectStream(
    projectId: string,
    thread: ThreadStore,
    opts: AGUIRequestOptions,
    run: {
      runId: string;
      traceparent?: string;
      resume?: InterruptDecision[];
      a2uiAction?: {
        version: '1.0';
        action: {
          name: string;
          surfaceId: string;
          sourceComponentId: string;
          timestamp: string;
          context: Record<string, unknown>;
          userMessage?: string;
        };
      };
    },
  ): Promise<boolean> {
    const key = threadKey(projectId, thread.id);
    const controller = new AbortController();
    this.fallbackRunAborts.set(key, controller);
    let terminal = false;
    let accepted = false;
    try {
      const messages = thread.wireMessages;
      for await (const ev of streamAguiRun(opts, {
        runId: run.runId,
        traceparent: run.traceparent,
        resume: run.resume,
        threadId: thread.id,
        messages,
        forwardedProps: {
          ...(run.a2uiAction ? { a2uiAction: run.a2uiAction } : {}),
          ...(projectId === SCRATCH_PROJECT_ID ? { ara: { agent: this.chatAgentFor(thread.id) } } : {}),
        },
        signal: controller.signal,
      })) {
        accepted = true;
        clientPerf.recordFirstEvent(run.runId);
        thread.applyEvent({ ...ev, runId: run.runId }, {
          isActive: projectId === this.activeProjectId && thread.id === this.activeThreadId,
        });
        this.syncThreadStatus(projectId, thread.id, thread.status);
        if (ev.type === 'RUN_FINISHED' || ev.type === 'RUN_ERROR') {
          terminal = true;
          clientPerf.finishRun(run.runId);
        }
      }
    } catch (err) {
      if (!controller.signal.aborted) this.pushRunError(thread, err);
    } finally {
      this.fallbackRunAborts.delete(key);
      if (!terminal) {
        clientPerf.cancelRun(run.runId);
        this.settleThreadDispatch(projectId, thread);
      }
      void this.refreshSessionsForProject(projectId);
    }
    return accepted;
  }

  async editQueueItem(entryId: string, text: string, kind?: 'steer' | 'followUp') {
    const thread = this.activeThread;
    try {
      const updated = await patchThreadQueueItem(this.reqOpts, thread.id, entryId, { text, kind });
      thread.queue = thread.queue.map((q) => (q.id === entryId ? updated : q));
    } catch (err) {
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async removeQueueItem(entryId: string) {
    const thread = this.activeThread;
    try {
      await deleteThreadQueueItem(this.reqOpts, thread.id, entryId);
      thread.queue = thread.queue.filter((q) => q.id !== entryId);
    } catch (err) {
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async withdrawLastQueueItem(): Promise<string | null> {
    const thread = this.activeThread;
    if (thread.queue.length === 0) return null;
    const last = thread.queue[thread.queue.length - 1];
    await this.removeQueueItem(last.id);
    thread.composerDraft = last.text;
    this.scheduleDraftPersist(thread.projectId, thread.id, last.text);
    return last.text;
  }

  async cancelActiveRun() {
    const projectId = this.activeProjectId;
    const thread = this.activeThread;
    const key = threadKey(projectId, thread.id);
    thread.pendingAskUser = null;
    const fallback = this.fallbackRunAborts.get(key);
    if (fallback) {
      fallback.abort();
      this.fallbackRunAborts.delete(key);
    }
    try {
      await cancelThreadRun(this.reqOptsFor(projectId), thread.id);
    } catch {
      // ignore if already finished
    }
    thread.settle();
    thread.isRunning = false;
    thread.activeRunId = null;
    thread.runStartedAtMs = null;
    thread.status = 'idle';
    this.syncThreadStatus(projectId, thread.id, 'idle');
    this.announce('Run cancelled');
  }

  async resolveInterrupts(decisions: InterruptDecision[]) {
    const projectId = this.activeProjectId;
    const thread = this.activeThread;
    if (thread.isRunning) return;
    await this.dispatchThreadRun(projectId, thread, this.reqOptsFor(projectId), { resume: decisions });
  }

  async submitAskUser(
    answers: Record<string, string[]>,
    customAnswers: Record<string, string>,
    cancelled = false,
  ) {
    const thread = this.activeThread;
    const pending = thread.pendingAskUser;
    if (!pending || thread.submittingRequestId === pending.request_id) return;
    thread.submittingRequestId = pending.request_id;
    try {
      await submitAskUserAnswer(this.reqOpts, pending.request_id, {
        answers,
        custom_answers: customAnswers,
        cancelled,
      });
      if (thread.pendingAskUser?.request_id === pending.request_id) {
        thread.pendingAskUser = null;
        if (thread.isRunning) {
          thread.status = 'running';
          this.syncThreadStatus(thread.projectId, thread.id, 'running');
        }
      }
      if (pending.approval_tool) {
        const action = cancelled ? 'Dismissed approval for' : answers.Approval?.[0] === 'Approve' ? 'Approved' : 'Denied';
        this.announce(`${action} ${pending.approval_tool}`);
      } else {
        this.announce(cancelled ? 'Dismissed question' : 'Submitted answer');
      }
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      if (thread.pendingAskUser?.request_id !== pending.request_id) return;
      if (err instanceof HttpStatusError && err.status === 404) {
        thread.pendingAskUser = null;
        this.showToast('Prompt expired on server.', 'warning');
        if (!(await this.hydrateThread(thread.projectId, thread.id))) {
          this.settleExpiredPrompt(thread);
        }
      } else {
        this.showToast(err instanceof Error ? err.message : String(err), 'error');
      }
    } finally {
      if (thread.submittingRequestId === pending.request_id) thread.submittingRequestId = null;
    }
  }

  /**
   * No snapshot to tell us what happened after a prompt expired (plain `/ag-ui`
   * servers): the run is still going only if this tab still holds its stream.
   */
  private settleExpiredPrompt(thread: ThreadStore) {
    if (thread.pendingAskUser) return;
    const key = threadKey(thread.projectId, thread.id);
    if (this.fallbackRunAborts.has(key)) {
      thread.status = 'running';
    } else {
      thread.settle();
      thread.isRunning = false;
      thread.activeRunId = null;
      thread.runStartedAtMs = null;
      thread.status = thread.pendingInterrupts.length > 0 ? 'needs_approval' : 'idle';
    }
    this.syncThreadStatus(thread.projectId, thread.id, thread.status);
  }

  // ── Dynamic Canvas UI & server actions ────────────────────────────────

  private handleCanvasCommit(
    projectId: string,
    threadId: string,
    commit: CanvasCommitValue,
    status: 'applied' | 'duplicate' | 'gap',
  ) {
    if (status === 'gap') {
      void this.resyncThreadSurfaces(projectId, threadId);
    }
    const isActive = projectId === this.activeProjectId && threadId === this.activeThreadId;
    const thread = this.ensureThread(projectId, threadId);

    // Keep active page synchronized with explicit revealPageId or valid page list.
    const validPageIds = new Set(thread.canvasPages.map((p) => p.id));
    if (commit.revealPageId && validPageIds.has(commit.revealPageId)) {
      thread.activeCanvasPageId = commit.revealPageId;
      if (thread.canvasUnreadByPage[commit.revealPageId]) {
        const nextUnread = { ...thread.canvasUnreadByPage };
        delete nextUnread[commit.revealPageId];
        thread.canvasUnreadByPage = nextUnread;
      }
    } else if (!validPageIds.has(thread.activeCanvasPageId)) {
      thread.activeCanvasPageId = thread.canvasPages[0]?.id ?? 'main';
    } else if (commit.op === 'render' || commit.op === 'update' || commit.op === 'promote') {
      const touchedPages = new Set<string>();
      if (commit.surface?.placement === 'canvas' && commit.surface.pageId) {
        touchedPages.add(commit.surface.pageId);
      }
      for (const s of commit.surfaces ?? []) {
        if (s.placement === 'canvas' && s.pageId) touchedPages.add(s.pageId);
      }
      let nextUnread: Record<string, number> | null = null;
      for (const pid of touchedPages) {
        if (pid !== thread.resolvedActiveCanvasPageId && validPageIds.has(pid)) {
          if (!nextUnread) nextUnread = { ...thread.canvasUnreadByPage };
          nextUnread[pid] = (nextUnread[pid] ?? 0) + 1;
        }
      }
      if (nextUnread) thread.canvasUnreadByPage = nextUnread;
    }

    if (!isActive) return;
    const tileCount = thread.canvasTiles.length;
    const hasMultiplePages = thread.canvasPages.length > 1;

    if (tileCount === 0 && !hasMultiplePages) {
      this.stageOpen = false;
      this.stageFocusedId = null;
      this.stageMobileTab = 'chat';
      thread.canvasUnreadCount = 0;
      return;
    }

    if (this.stageFocusedId && !thread.canvasTiles.some((t) => t.instanceId === this.stageFocusedId)) {
      this.stageFocusedId = null;
    }

    if (commit.revealHint === 'user') {
      this.stageOpen = true;
      this.stageUserCollapsed = false;
      this.stageMobileTab = 'canvas';
      thread.canvasUnreadCount = 0;
      return;
    }

    if (commit.revealHint === 'auto') {
      const hasDraft = Boolean(this.composerDraft.trim());
      if (!this.stageOpen && !this.stageUserCollapsed && !hasDraft) {
        this.stageOpen = true;
        if (this.stageMobileTab !== 'canvas') thread.canvasUnreadCount += 1;
      } else if (!this.stageOpen || this.stageMobileTab !== 'canvas') {
        thread.canvasUnreadCount += 1;
      }
      return;
    }

    if (commit.op === 'update' && (!this.stageOpen || this.stageMobileTab !== 'canvas')) {
      thread.canvasUnreadCount += 1;
    }
  }

  private canvasResyncs = new Map<string, Promise<void>>();

  async resyncThreadSurfaces(projectId: string, threadId: string) {
    const key = threadKey(projectId, threadId);
    const inflight = this.canvasResyncs.get(key);
    if (inflight) return inflight;
    const thread = this.ensureThread(projectId, threadId);
    const resync = (async () => {
      try {
        for (let attempt = 0; attempt < 2; attempt += 1) {
          const proj = await fetchThreadSurfaces(this.reqOptsFor(projectId), threadId);
          if (this.threadMap.get(key) !== thread) return;
          if (proj.canvasRev >= thread.canvasRev) {
            thread.applySurfacesProjection(proj);
            return;
          }
        }
      } catch {
        // Keep the gap pending so the next commit retries the fetch.
      }
    })();
    this.canvasResyncs.set(key, resync);
    try {
      await resync;
    } finally {
      this.canvasResyncs.delete(key);
    }
  }

  openStage(focusInstanceId?: string | null) {
    this.stageOpen = true;
    this.stageUserCollapsed = false;
    this.stageMobileTab = 'canvas';
    this.activeThread.canvasUnreadCount = 0;
    if (focusInstanceId) {
      this.highlightCanvasTile(focusInstanceId);
    }
    void this.refreshCanvasTemplates(this.activeProjectId);
  }

  closeStage() {
    this.stageOpen = false;
    this.stageUserCollapsed = true;
    this.stageFocusedId = null;
    this.stageMobileTab = 'chat';
    this.activeThread.canvasUnreadCount = 0;
  }

  toggleStage() {
    if (this.stageOpen) this.closeStage();
    else this.openStage();
  }

  setStageMobileTab(tab: 'chat' | 'canvas') {
    this.stageMobileTab = tab;
    if (tab === 'canvas') {
      this.stageOpen = true;
      this.stageUserCollapsed = false;
      this.activeThread.canvasUnreadCount = 0;
    }
  }

  setStageSplitRatio(ratio: number, persist = true) {
    const clamped = Math.max(0.32, Math.min(0.72, ratio));
    this.stageSplitRatio = clamped;
    if (!persist) return;
    try {
      localStorage.setItem(STAGE_SPLIT_STORAGE_KEY, String(clamped));
    } catch {
      // ignore
    }
  }

  focusCanvasTile(instanceId: string | null) {
    this.stageFocusedId = instanceId;
    this.reportCanvasPresence();
  }

  private reportCanvasPresence() {
    if (!this.connected) return;
    const thread = this.activeThread;
    if (!thread?.id) return;
    void postCanvasPresence(this.reqOptsFor(thread.projectId), thread.id, {
      activePageId: thread.activeCanvasPageId || 'main',
      focusedInstanceId: this.stageFocusedId,
    }).catch(() => {});
  }

  toggleFollowAgent() {
    this.followAgent = !this.followAgent;
  }

  toggleCopilot() {
    this.copilotOpen = !this.copilotOpen;
  }

  toggleWebLayout() {
    this.webLayoutUserSet = true;
    this.webLayout = this.webLayout === 'canvas-first' ? 'chat-first' : 'canvas-first';
    if (this.webLayout === 'canvas-first') {
      this.stageOpen = true;
      this.stageUserCollapsed = false;
      void this.ensureDefaultCanvasApplied();
    }
  }

  async ensureDefaultCanvasApplied() {
    const tpl = this.defaultCanvasTemplate;
    if (!tpl || !this.connected) return;
    const thread = this.activeThread;
    if (thread.canvasTiles.length > 0) return;
    try {
      await this.applyCanvasTemplate(tpl);
    } catch {
      // Template may not exist in this workspace; leave Canvas empty cleanly.
    }
  }

  private handleCanvasActivity(
    projectId: string,
    threadId: string,
    act: import('../types').CanvasActivityEvent,
  ) {
    const isActive = projectId === this.activeProjectId && threadId === this.activeThreadId;
    const entry: CanvasActivityEntry = { ...act, updatedAtMs: Date.now() };
    this.canvasActivityByInstance = {
      ...this.canvasActivityByInstance,
      [act.instanceId]: entry,
    };
    const prevTimer = this.canvasActivityTimers.get(act.instanceId);
    if (prevTimer !== undefined) {
      window.clearTimeout(prevTimer);
      this.canvasActivityTimers.delete(act.instanceId);
    }
    if (act.phase !== 'running') {
      const timer = window.setTimeout(() => {
        const next = { ...this.canvasActivityByInstance };
        if (next[act.instanceId]?.callId === act.callId) {
          delete next[act.instanceId];
          this.canvasActivityByInstance = next;
        }
        this.canvasActivityTimers.delete(act.instanceId);
      }, 2600);
      this.canvasActivityTimers.set(act.instanceId, timer);
    }
    if (isActive && act.actor === 'model' && act.phase === 'running') {
      if (this.followAgent && act.pageId) {
        const thread = this.activeThread;
        if (thread.canvasPages.some((p) => p.id === act.pageId)) {
          thread.activeCanvasPageId = act.pageId;
        }
      }
      this.highlightCanvasTile(act.instanceId);
    }
  }

  highlightCanvasTile(instanceId: string) {
    this.stageHighlightedId = instanceId;
    if (this.highlightTimer !== null) window.clearTimeout(this.highlightTimer);
    this.highlightTimer = window.setTimeout(() => {
      this.stageHighlightedId = null;
      this.highlightTimer = null;
    }, 1800);
  }

  jumpToCanvasTile(instanceId: string) {
    const rec = this.activeThread.surfacesById[instanceId];
    if (rec?.pageId) {
      this.selectCanvasPage(rec.pageId);
    }
    this.openStage(instanceId);
  }

  selectCanvasPage(pageId: string) {
    const thread = this.activeThread;
    if (!thread.canvasPages.some((p) => p.id === pageId)) return;
    thread.activeCanvasPageId = pageId;
    if (thread.canvasUnreadByPage[pageId]) {
      const next = { ...thread.canvasUnreadByPage };
      delete next[pageId];
      thread.canvasUnreadByPage = next;
    }
    if (this.stageFocusedId) {
      const focused = thread.surfacesById[this.stageFocusedId];
      if (!focused || focused.pageId !== pageId) {
        this.stageFocusedId = null;
      }
    }
    this.reportCanvasPresence();
  }

  async createCanvasPage(title: string, afterPageId?: string) {
    const thread = this.activeThread;
    const trimmed = title.trim();
    if (!trimmed) return;
    try {
      const res = await createThreadCanvasPage(this.reqOpts, thread.id, {
        title: trimmed,
        afterPageId,
      });
      if (res.commit) {
        thread.applyEvent(
          { type: 'CUSTOM', name: 'ara.canvas.commit', value: res.commit },
          {
            isActive: true,
            onCanvasCommit: (c, st) => this.handleCanvasCommit(thread.projectId, thread.id, c, st),
          },
        );
      }
      this.selectCanvasPage(res.page.id);
      this.openStage();
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async renameCanvasPage(pageId: string, title: string) {
    const thread = this.activeThread;
    const trimmed = title.trim();
    if (!trimmed) return;
    try {
      const res = await renameThreadCanvasPage(this.reqOpts, thread.id, pageId, trimmed);
      if (res.commit) {
        thread.applyEvent(
          { type: 'CUSTOM', name: 'ara.canvas.commit', value: res.commit },
          {
            isActive: true,
            onCanvasCommit: (c, st) => this.handleCanvasCommit(thread.projectId, thread.id, c, st),
          },
        );
      }
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async reorderCanvasPages(pageOrder: string[]) {
    const thread = this.activeThread;
    try {
      const res = await reorderThreadCanvasPages(this.reqOpts, thread.id, {
        pageOrder,
        expectedLayoutRev: thread.canvasLayout.layoutRev,
      });
      if (res.commit) {
        thread.applyEvent(
          { type: 'CUSTOM', name: 'ara.canvas.commit', value: res.commit },
          {
            isActive: true,
            onCanvasCommit: (c, st) => this.handleCanvasCommit(thread.projectId, thread.id, c, st),
          },
        );
      }
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      if (err instanceof HttpStatusError && err.status === 409) {
        await this.resyncThreadSurfaces(thread.projectId, thread.id);
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async removeCanvasPage(pageId: string, moveTilesTo?: string) {
    const thread = this.activeThread;
    try {
      const res = await removeThreadCanvasPage(this.reqOpts, thread.id, pageId, moveTilesTo);
      if (res.commit) {
        thread.applyEvent(
          { type: 'CUSTOM', name: 'ara.canvas.commit', value: res.commit },
          {
            isActive: true,
            onCanvasCommit: (c, st) => this.handleCanvasCommit(thread.projectId, thread.id, c, st),
          },
        );
      }
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async moveCanvasTileToPage(instanceId: string, targetPageId: string, targetPageTitle?: string) {
    const thread = this.activeThread;
    try {
      const res = await moveThreadSurfaceToPage(this.reqOpts, thread.id, instanceId, {
        targetPageId,
        targetPageTitle,
      });
      if (res.commit) {
        thread.applyEvent(
          { type: 'CUSTOM', name: 'ara.canvas.commit', value: res.commit },
          {
            isActive: true,
            onCanvasCommit: (c, st) => this.handleCanvasCommit(thread.projectId, thread.id, c, st),
          },
        );
      }
      const targetPage = thread.canvasPages.find((p) => p.id === res.pageId);
      this.showToast(`Moved tile to “${targetPage?.title ?? res.pageId}”.`, 'info');
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async promoteSurface(instanceId: string, size?: TileSize) {
    const thread = this.activeThread;
    const pageId = thread.resolvedActiveCanvasPageId;
    try {
      const res = await promoteThreadSurface(
        this.reqOpts,
        thread.id,
        instanceId,
        { ...(size ? { size } : {}), pageId },
      );
      if (res.commit) {
        thread.applyEvent(
          { type: 'CUSTOM', name: 'ara.canvas.commit', value: res.commit },
          {
            isActive: true,
            onCanvasCommit: (c, st) => this.handleCanvasCommit(thread.projectId, thread.id, c, st),
          },
        );
      }
      this.openStage(instanceId);
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      if (err instanceof HttpStatusError && err.status === 409) {
        await this.resyncThreadSurfaces(thread.projectId, thread.id);
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async arrangeCanvas(order?: string[], sizes?: Record<string, TileSize>, pageId?: string) {
    const thread = this.activeThread;
    try {
      const res = await arrangeThreadSurfaces(this.reqOpts, thread.id, {
        expectedLayoutRev: thread.canvasLayout.layoutRev,
        order,
        sizes,
        pageId,
      });
      if (res.commit) {
        thread.applyEvent(
          { type: 'CUSTOM', name: 'ara.canvas.commit', value: res.commit },
          {
            isActive: true,
            onCanvasCommit: (c, st) => this.handleCanvasCommit(thread.projectId, thread.id, c, st),
          },
        );
      }
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      if (err instanceof HttpStatusError && err.status === 409) {
        await this.resyncThreadSurfaces(thread.projectId, thread.id);
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async resetCanvasLayout() {
    const thread = this.activeThread;
    try {
      const res = await resetThreadSurfacesLayout(this.reqOpts, thread.id);
      if (res.commit) {
        thread.applyEvent(
          { type: 'CUSTOM', name: 'ara.canvas.commit', value: res.commit },
          { isActive: true },
        );
      }
      this.showToast('Canvas arrangement handed back to agent.', 'info');
    } catch (err) {
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async refreshCanvasTemplates(projectId = this.activeProjectId) {
    this.canvasTemplatesLoading = true;
    try {
      const data = await fetchCanvasTemplates(this.reqOptsFor(projectId));
      this.projectCanvasTemplates = {
        ...this.projectCanvasTemplates,
        [projectId]: data.templates,
      };
    } catch (err) {
      if (err instanceof UnauthorizedError) this.authRequired = true;
    } finally {
      this.canvasTemplatesLoading = false;
    }
  }

  async applyCanvasTemplate(
    name: string,
    opts?: {
      data?: Record<string, unknown> | null;
      mode?: 'replace' | 'append' | 'new_page' | null;
      tileIds?: string[] | null;
      pageId?: string | null;
      pageTitle?: string | null;
    },
  ) {
    const thread = this.activeThread;
    try {
      const res = await applyThreadCanvasTemplate(this.reqOpts, thread.id, {
        name,
        data: opts?.data,
        mode: opts?.mode,
        tileIds: opts?.tileIds,
        pageId: opts?.pageId,
        pageTitle: opts?.pageTitle,
      });
      if (res.commit) {
        thread.applyEvent(
          { type: 'CUSTOM', name: 'ara.canvas.commit', value: res.commit },
          {
            isActive: true,
            onCanvasCommit: (c, st) => this.handleCanvasCommit(thread.projectId, thread.id, c, st),
          },
        );
      }
      this.openStage();
      this.showToast(
        `Opened Canvas template “${res.templateName}” (${res.tileCount} tile${res.tileCount === 1 ? '' : 's'}).`,
        'info',
      );
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async saveCanvasTemplate(input: SaveCanvasTemplateInput): Promise<boolean> {
    const thread = this.activeThread;
    try {
      const res = await saveThreadCanvasTemplate(this.reqOpts, thread.id, input);
      await this.refreshCanvasTemplates(thread.projectId);
      const skipped =
        res.skippedExtensionTiles.length > 0
          ? ` (skipped ${res.skippedExtensionTiles.length} plugin tile${res.skippedExtensionTiles.length === 1 ? '' : 's'})`
          : '';
      this.showToast(
        `Saved template “${res.name}” (${res.tileCount} tile${res.tileCount === 1 ? '' : 's'}) to ${res.scope}${skipped}.`,
        'info',
      );
      return true;
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return false;
      }
      throw err;
    }
  }

  async deleteSavedCanvasTemplate(name: string, scope: 'workspace' | 'user') {
    try {
      await deleteCanvasTemplate(this.reqOpts, name, scope);
      await this.refreshCanvasTemplates(this.activeProjectId);
      this.showToast(`Deleted Canvas template “${name}”.`, 'info');
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async dismissSurface(instanceId: string) {
    const thread = this.activeThread;
    const rec = thread.surfacesById[instanceId];
    const title = rec?.payload.title || rec?.surfaceId || 'Tile';
    try {
      const res = await dismissThreadSurface(this.reqOpts, thread.id, instanceId);
      if (res.commit) {
        thread.applyEvent(
          { type: 'CUSTOM', name: 'ara.canvas.commit', value: res.commit },
          {
            isActive: true,
            onCanvasCommit: (c, st) => this.handleCanvasCommit(thread.projectId, thread.id, c, st),
          },
        );
      }
      if (res.undoToken) {
        this.undoDismiss = {
          projectId: thread.projectId,
          threadId: thread.id,
          instanceId,
          title,
          undoToken: res.undoToken,
        };
        this.announce(`Dismissed “${title}”. Actions available`);
        this.scheduleUndoTimeout(9500);
      }
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async restoreDismissedSurface() {
    const pending = this.undoDismiss;
    if (!pending) return;
    this.dismissUndo();
    try {
      const res = await restoreThreadSurface(
        this.reqOptsFor(pending.projectId),
        pending.threadId,
        pending.instanceId,
        pending.undoToken,
      );
      const thread = this.ensureThread(pending.projectId, pending.threadId);
      thread.applyEvent(
        { type: 'CUSTOM', name: 'ara.canvas.commit', value: res.commit },
        {
          isActive: pending.projectId === this.activeProjectId && pending.threadId === this.activeThreadId,
          onCanvasCommit: (c, st) => this.handleCanvasCommit(pending.projectId, pending.threadId, c, st),
        },
      );
    } catch (err) {
      this.showToast(err instanceof Error ? err.message : 'Undo window expired.', 'warning');
    }
  }

  updateManagedSurfaceDataModel(instanceId: string, nextDataModel: Record<string, unknown>) {
    const thread = this.activeThread;
    const prevRec = thread.surfacesById[instanceId];
    const prevModel =
      prevRec && prevRec.payload.kind === 'a2ui' ? prevRec.payload.dataModel : undefined;
    updateCanvasDraft(thread, instanceId, nextDataModel);
    if (prevRec && prevRec.placement === 'canvas' && this.connected) {
      const patch = diffDataModelPaths(prevModel, nextDataModel);
      if (Object.keys(patch).length > 0) {
        this.draftSyncQueue.enqueue(thread.projectId, thread.id, instanceId, patch);
      }
    }
  }

  async confirmPendingToolAction() {
    const pending = this.pendingToolConfirmation;
    this.pendingToolConfirmation = null;
    if (!pending) return;
    await this.triggerSurfaceAction(pending.instanceId, pending.actionMsg, { confirmed: true });
  }

  cancelPendingToolAction() {
    this.pendingToolConfirmation = null;
  }

  async triggerSurfaceAction(
    instanceId: string | null,
    actionMsg: {
      version: '1.0';
      action: {
        name: string;
        surfaceId: string;
        sourceComponentId: string;
        timestamp: string;
        context: Record<string, unknown>;
        userMessage?: string;
      };
    },
    opts?: { confirmed?: boolean },
  ) {
    if (!instanceId) {
      await this.triggerA2UIAction(actionMsg);
      return;
    }
    await this.draftSyncQueue.flush(instanceId);
    const thread = this.activeThread;
    const { action } = actionMsg;
    const projectId = thread.projectId;
    const currentRec = thread.surfacesById[instanceId];
    const currentDataModel =
      currentRec?.payload.kind === 'a2ui' ? currentRec.payload.dataModel : undefined;
    this.startMultiplexedStream(projectId);
    try {
      const res = await triggerThreadSurfaceAction(this.reqOptsFor(projectId), thread.id, {
        instanceId,
        surfaceId: action.surfaceId,
        action,
        ...(currentDataModel ? { dataModel: currentDataModel } : {}),
        ...(opts?.confirmed ? { confirmed: true } : {}),
        model: thread.modelLabel ?? undefined,
        reasoningEffort: thread.reasoningEffort ?? undefined,
        permissionMode: thread.permissionMode ?? undefined,
      });
      if (!res.ok && res.code === 'confirmation_required' && res.confirmation) {
        this.pendingToolConfirmation = {
          projectId,
          threadId: thread.id,
          instanceId,
          actionMsg,
          confirmation: res.confirmation,
        };
        return;
      }
      if (!res.ok && res.detail) {
        this.showToast(res.detail, 'error');
        return;
      }
      if (res.dataModel && typeof res.dataModel === 'object') {
        updateCanvasDraft(thread, instanceId, res.dataModel);
      }
      if (res.message) {
        this.showToast(res.message, 'info');
      }
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      if (err instanceof HttpStatusError && err.status === 409) {
        this.showToast(err.message || 'Surface expired after reload; re-run command.', 'warning');
        return;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  updateA2UIDataModel(surfaceId: string, nextDataModel: Record<string, unknown>) {
    const thread = this.activeThread;
    const item = thread.items.find((it) => it.kind === 'a2ui' && it.id === surfaceId);
    if (item && item.kind === 'a2ui') {
      item.surface = { ...item.surface, dataModel: nextDataModel };
    }
  }

  async triggerA2UIAction(actionMsg: {
    version: '1.0';
    action: {
      name: string;
      surfaceId: string;
      sourceComponentId: string;
      timestamp: string;
      context: Record<string, unknown>;
      userMessage?: string;
    };
  }) {
    const { action } = actionMsg;
    // Plugin-owned namespaced surfaces (`<plugin>:<local>`) dispatch directly (0 LLM tokens).
    if (action.surfaceId.includes(':')) {
      const thread = this.activeThread;
      try {
        for await (const ev of dispatchA2UIAction(this.reqOpts, {
          version: '1.0',
          action,
          threadId: thread.id,
        })) {
          thread.applyEvent(ev, { isActive: true });
          this.syncThreadStatus(thread.projectId, thread.id, thread.status);
        }
      } catch (err) {
        if (err instanceof UnauthorizedError) {
          this.authRequired = true;
          return;
        }
        if (err instanceof HttpStatusError && err.status === 409) {
          this.showToast(err.message || 'Surface expired after reload; re-run command.', 'warning');
          return;
        }
        this.showToast(err instanceof Error ? err.message : String(err), 'error');
      }
      return;
    }

    // Model-authored surface action: NEVER route through `sendPrompt` / `handleSlashCommand`
    // (a model-controlled `userMessage` starting with `/` must not invoke local commands!).
    const projectId = this.activeProjectId;
    const thread = this.activeThread;
    if (thread.isRunning) {
      this.showToast('Wait for the current turn to finish before triggering this action.', 'warning');
      return;
    }
    const opts = this.reqOptsFor(projectId);
    this.ensureProjectExpanded(projectId);
    this.ensureThreadInProjectSessions(projectId, thread, { touchUpdatedAt: true });
    this.syncDocumentTitle();
    await this.dispatchThreadRun(projectId, thread, opts, {
      a2uiAction: actionMsg,
    });
  }

  private async handleSlashCommand(raw: string) {
    const trimmed = raw.trim();
    const parts = trimmed.slice(1).split(/\s+/);
    const cmd = (parts[0] || '').toLowerCase();
    const rest = trimmed.slice(1 + cmd.length).trim();

    if (cmd === 'new' || cmd === 'clear') {
      this.newSession();
      return;
    }
    if (cmd === 'fork') {
      await this.forkActiveSession();
      return;
    }
    if (cmd === 'reload') {
      await this.reloadServerPlugins();
      return;
    }
    if (cmd === 'compact') {
      await this.compactActiveThread(rest || null);
      return;
    }
    if (cmd === 'export') {
      const fmt = rest.toLowerCase() === 'jsonl' ? 'jsonl' : 'html';
      await this.exportActiveThread(fmt);
      return;
    }
    if (cmd === 'worktree') {
      await this.isolateActiveThreadWorktree(rest || null);
      return;
    }
    if (cmd === 'scratch') {
      await this.startQuickWork(rest || undefined);
      return;
    }
    if (cmd === 'effort') {
      const rawEffort = rest.toLowerCase();
      if (!rawEffort || rawEffort === 'default' || rawEffort === 'auto') {
        await this.selectReasoningEffort(null);
      } else {
        const mapped = rawEffort === 'extra' ? 'xhigh' : rawEffort;
        await this.selectReasoningEffort(mapped as ReasoningEffort);
      }
      return;
    }
    if (cmd === 'mode') {
      const m = rest.toLowerCase();
      if (m === 'auto' || m === 'full' || m === 'read-only') {
        await this.selectPermissionMode(m);
      } else {
        this.showToast('Usage: /mode auto | full | read-only', 'warning');
      }
      return;
    }

    // Core commands ALWAYS take precedence over web-registered commands.
    const coreCommands = this.projectHealth[this.activeProjectId]?.commands ?? [];
    const slashCmd = `/${cmd}`;
    const isCoreCmd = coreCommands.some((c) => c.name.toLowerCase() === slashCmd);
    const webCmd = !isCoreCmd ? this.customizations.getCommand(slashCmd) : undefined;
    if (webCmd) {
      try {
        await webCmd.run(rest);
      } catch (err) {
        this.showToast(err instanceof Error ? err.message : String(err), 'error');
      }
      return;
    }

    if (cmd === 'canvas') {
      this.toggleStage();
      return;
    }

    // Core plugin command / prompt template
    const thread = this.activeThread;
    try {
      for await (const ev of streamCommand(this.reqOpts, trimmed.slice(1), undefined, thread.id)) {
        thread.applyEvent(ev, {
          isActive: true,
          onCanvasCommit: (c, st) => this.handleCanvasCommit(thread.projectId, thread.id, c, st),
        });
        this.syncThreadStatus(thread.projectId, thread.id, thread.status);
      }
      await this.refreshSessions();
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }
}
