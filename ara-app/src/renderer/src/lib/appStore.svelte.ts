import type { A2UIActionMessage } from '@ara/ui/a2ui';
import { CANVAS_COMMIT_EVENT_NAME, CANVAS_ACTIVITY_EVENT_NAME, SESSION_UPDATED_EVENT_NAME } from '@ara/ui/protocol';
import type { CanvasActivityEvent, CanvasCommitValue, ThreadSurfacesProjection } from '@ara/ui/protocol/canvas';
import type { AGUIEvent } from '@ara/ui/protocol/events';
import type { AraAppBridge, AraBridgeStatus, AraStreamEvent, DeepLinkTarget } from '../../../shared/ipc';
import { ActivityStore } from './activityStore.svelte';
import type {
  AuditEntryRecord, AutonomyMode, LayoutMode, LogBufferState, ModuleTemplateSummary,
  PendingModuleConfirmation, RecentChat, SaveModuleInput, StatusNotice, SurfaceActionResponse,
} from './appTypes';
import { getAraBridge, toIpcPlain } from './bridge';
import { ChatSession } from './chatSession.svelte';
import { buildCodriverContext } from './codriverContext';
import { codriverThreadId } from './copilotClient';
import { McpConnectionsStore } from './mcpConnections.svelte';
import { fetchAuditEntries, fetchLogStreamBatch } from './opsApi';
import { PageState } from './pageState.svelte';
import { scopeRoutes, type Workspace } from './scopeRoutes';
import { extractLogStreamIds, normalizeMountedTiles, type MountedTile } from './surfaces';
import { syncAppCapabilities } from './uiCapabilities';

export type { AuditEntryRecord, AutonomyMode, LayoutMode, LogBufferState, ModuleTemplateSummary } from './appTypes';

type SurfacesResponse = ThreadSurfacesProjection | { surfaces?: ThreadSurfacesProjection };

function unwrapProjection(data?: SurfacesResponse | null): ThreadSurfacesProjection | undefined {
  if (!data || typeof data !== 'object') return undefined;
  const nested = 'surfaces' in data ? data.surfaces : undefined;
  if (Array.isArray(nested)) return data as ThreadSurfacesProjection;
  if (nested && typeof nested === 'object') return nested;
  return undefined;
}

export class AraAppStore {
  private readonly bridge: AraAppBridge;
  private readonly page: PageState;
  private stopSse: (() => void) | null = null;
  private stopCodriverEvents: (() => void) | null = null;
  private stopDeepLinks: (() => void) | null = null;
  private stopEnvListener: (() => void) | null = null;
  private refreshTimer: ReturnType<typeof setTimeout> | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private reconnectAttempt = 0;
  private disposed = false;
  private navigation = 0;
  private connection = 0;
  private changingConnection = false;
  private mcpSync: { runtimeId: string } | null = null;

  viewId = $state('');
  status = $state<AraBridgeStatus | null>(null);
  runtimeId = $state<string | null>(null);
  canvasRev = $state(0);
  connected = $state(false);
  reconnecting = $state(false);
  loading = $state(false);
  templates = $state<ModuleTemplateSummary[]>([]);
  workspace = $state<Workspace | null>(null);
  recentChats = $state<RecentChat[]>([]);
  activeModuleId = $derived(this.workspace?.kind === 'module' ? this.workspace.moduleId : null);
  activeRecordId = $state<string | number | null>(null);
  tiles = $state<MountedTile[]>([]);
  get pageState() { return this.page.data; }
  get pageRev() { return this.page.rev; }
  autonomyMode = $state<AutonomyMode>('assist');
  autonomyCeiling = $state<AutonomyMode>('assist');
  layoutMode = $state<LayoutMode>('master-detail');
  omnibarOpen = $state(false);
  copilotOpen = $state(false);
  auditOpen = $state(false);
  saveModuleOpen = $state(false);
  connectionsOpen = $state(false);
  auditEntries = $state<AuditEntryRecord[]>([]);
  logBuffers = $state<Record<string, LogBufferState>>({});
  pendingConfirmation = $state<PendingModuleConfirmation | null>(null);
  private statusNotice = $state<StatusNotice | null>(null);
  private dismissedMcpWarning = $state('');
  get notice(): StatusNotice | null {
    const warning = this.mcp.syncWarning;
    return this.statusNotice ?? (warning && warning !== this.dismissedMcpWarning ? { tone: 'warn', text: warning } : null);
  }
  set notice(value: StatusNotice | null) { this.statusNotice = value; }
  actionBusy = $state(false);

  readonly codriverSession: ChatSession;
  readonly chatWorkspaceSession: ChatSession;
  readonly activity = new ActivityStore();
  readonly mcp: McpConnectionsStore;

  activeRoute = $derived.by(() => {
    const env = this.status?.activeEnv;
    const prefix = env && env !== 'local' ? `env/${env}/` : '';
    if (this.workspace?.kind === 'chat') return `${prefix}chat/${this.workspace.threadId ?? 'new'}`;
    if (!this.activeModuleId) return `${prefix}home`;
    const route = `${prefix}module/${this.activeModuleId}`;
    return this.activeRecordId !== null && this.activeRecordId !== '' ? `${route}/record/${this.activeRecordId}` : route;
  });

  codriverContext = $derived(buildCodriverContext({
    moduleId: this.activeModuleId ?? '',
    moduleTitle: this.templates.find((template) => template.name === this.activeModuleId)?.title || this.activeModuleId || '',
    viewId: this.viewId, pageState: this.pageState, pageRev: this.pageRev, autonomyMode: this.autonomyMode,
  }));

  constructor(bridge?: AraAppBridge, private fixedViewId?: string) {
    this.bridge = bridge ?? getAraBridge();
    this.viewId = fixedViewId ?? `win-${Math.random().toString(36).slice(2, 10)}`;
    this.page = new PageState(this.bridge, (text) => { this.notice = { tone: 'err', text }; });
    this.mcp = new McpConnectionsStore(this.bridge.mcp);
    const canvasCallbacks = {
      onCanvasCommit: (commit: CanvasCommitValue) => this.handleCanvasCommit(commit),
      onCanvasActivity: (event: CanvasActivityEvent) => this.activity.handle(event),
    };
    this.codriverSession = new ChatSession(this.bridge, {
      ...canvasCallbacks,
      identity: () => this.activeModuleId ? {
        sessionId: codriverThreadId(this.activeModuleId, this.viewId), title: `CoDriver · ${this.activeModuleId}`,
      } : undefined,
      onAskUser: () => {
        if (this.activeModuleId) {
          this.auditOpen = false;
          this.copilotOpen = true;
        }
      },
      onStaleCoDriver: async () => {
        const module = this.activeModuleId;
        return module && await this.page.load(module, this.viewId) && module === this.activeModuleId
          ? this.forwardedCoDriverProps() : null;
      },
    });
    this.chatWorkspaceSession = new ChatSession(this.bridge, {
      ...canvasCallbacks,
      onThread: (threadId) => {
        if (this.workspace?.kind !== 'chat') return;
        this.workspace = { kind: 'chat', threadId };
        this.subscribeWorkspace();
        void this.refreshRecentChats();
      },
      onDone: () => void this.refreshRecentChats(),
    });
  }

  destroy(): void {
    this.disposed = true;
    this.navigation++;
    this.connection++;
    this.mcpSync = null;
    this.stopSubscriptions();
    this.stopDeepLinks?.();
    this.stopEnvListener?.();
    this.codriverSession.reset();
    this.chatWorkspaceSession.reset();
    this.activity.destroy();
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
  }

  async bootstrap(): Promise<void> {
    this.loading = true;
    try {
      this.stopDeepLinks = this.bridge.onDeepLink((target) => { void this.handleDeepLink(target); });
      this.stopEnvListener = this.bridge.onEnvironmentChanged((status) => {
        if (!this.changingConnection) {
          this.resetConnection();
          this.status = status;
          void this.syncFromServer();
        }
      });
      const status = await this.bridge.getStatus();
      this.status = status;
      if (!this.fixedViewId && status.windowId) this.viewId = status.windowId;
      await this.syncFromServer();
      if (status.initialDeepLink) await this.handleDeepLink(status.initialDeepLink);
      else if (status.initialRecord && this.activeModuleId) this.activateRecord(this.parseRecordId(status.initialRecord));
    } catch (error) {
      this.connectionError(error);
    } finally {
      this.loading = false;
    }
  }

  connect(serverUrl: string, token?: string, clearToken = false, envName?: string, label?: string): Promise<boolean> {
    return this.changeConnection(() =>
      this.bridge.setConnection({ envName, label, serverUrl, token: token?.trim() || undefined, clearToken }));
  }

  switchEnvironment(envName: string): Promise<boolean> {
    return this.changeConnection(() => this.bridge.switchEnvironment(envName));
  }

  private async changeConnection(change: () => Promise<AraBridgeStatus>): Promise<boolean> {
    if (this.changingConnection) return false;
    this.changingConnection = true;
    this.loading = true;
    this.notice = null;
    try {
      const status = await change();
      if (this.status?.activeEnv !== status.activeEnv || this.status?.serverUrl !== status.serverUrl) {
        this.resetConnection();
      } else {
        // Main closes streams even when only the daemon token changed.
        this.codriverSession.reset();
        this.mcpSync = null;
        this.mcp.reset();
      }
      this.status = status;
      await this.syncFromServer();
      return this.connected;
    } catch (error) {
      this.notice = { tone: 'err', text: error instanceof Error ? error.message : 'Connection update failed.' };
      return false;
    } finally {
      this.changingConnection = false;
      this.loading = false;
    }
  }

  private resetConnection(): void {
    this.connection++;
    this.runtimeId = null;
    this.connected = false;
    this.templates = [];
    this.recentChats = [];
    this.auditEntries = [];
    this.mcpSync = null;
    this.mcp.reset();
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    this.reconnectTimer = null;
    this.enterWorkspace(null);
  }

  async tearOutModule(moduleId?: string | null, recordId?: string | number | null): Promise<void> {
    const target = moduleId ?? this.activeModuleId;
    if (!target) return;
    const record = recordId !== undefined ? recordId : this.activeRecordId;
    const result = await this.bridge.openWindow({ moduleId: target, recordId: record == null ? undefined : String(record) });
    if (result.ok) this.notice = { tone: 'info', text: `Opened ${target} in window ${result.windowId}.` };
  }

  async handleDeepLink(target: DeepLinkTarget): Promise<void> {
    if (target.env && target.env !== this.status?.activeEnv && this.status?.environments.some((env) => env.name === target.env)) {
      if (!await this.switchEnvironment(target.env)) return;
    }
    if (target.moduleId !== this.activeModuleId) await this.openModule(target.moduleId);
    if (target.moduleId !== this.activeModuleId) return;
    if (target.recordId) this.activateRecord(this.parseRecordId(target.recordId));
    this.notice = { tone: 'info', text: `Opened ${this.activeRoute} via ara://.` };
  }

  private parseRecordId(raw: string): string | number {
    return /^\d+$/.test(raw) ? Number(raw) : raw;
  }

  private async syncFromServer(): Promise<void> {
    const connection = ++this.connection;
    const health = await this.bridge.request<{ runtimeId?: string }>({ path: '/health' });
    if (connection !== this.connection) return;
    if (!health.ok) {
      this.connectionError(`Cannot reach Ara server (${health.error || `HTTP ${health.status}`}).`);
      this.scheduleReconnect();
      return;
    }
    const runtimeId = health.data?.runtimeId ?? null;
    const restarted = Boolean(this.runtimeId && runtimeId !== this.runtimeId);
    this.runtimeId = runtimeId;
    this.connected = true;
    this.reconnecting = false;
    this.reconnectAttempt = 0;
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    this.reconnectTimer = null;
    void this.syncMcp(runtimeId);
    void syncAppCapabilities(this.bridge, this.viewId);

    const auto = await this.bridge.request<{ autonomyMode?: AutonomyMode; autonomyCeiling?: AutonomyMode; mode?: AutonomyMode }>({ path: '/runtime/autonomy' });
    if (connection !== this.connection) return;
    const mode = auto.data?.autonomyMode ?? auto.data?.mode;
    if (mode === 'observe' || mode === 'assist') this.autonomyMode = mode;
    const ceiling = auto.data?.autonomyCeiling;
    this.autonomyCeiling = ceiling === 'observe' || ceiling === 'assist' ? ceiling : 'assist';
    await Promise.all([this.refreshTemplates(), this.refreshRecentChats()]);
    if (connection !== this.connection) return;

    if (this.workspace?.kind === 'chat') {
      if (this.workspace.threadId) await this.openChat(this.workspace.threadId);
      return;
    }
    const module = this.activeModuleId ?? this.templates.find((tpl) => tpl.name === this.status?.startModule)?.name
      ?? this.templates.find((tpl) => tpl.kind === 'live_module')?.name ?? this.templates[0]?.name;
    if (module && (!this.activeModuleId || restarted)) await this.openModule(module, { preserveViewState: restarted });
    else if (module) {
      await this.refreshSurfaces();
      this.subscribeWorkspace();
      if (!this.codriverSession.streaming) await this.restoreCoDriver(module);
    } else this.openNewChat();
  }

  private async syncMcp(runtimeId: string | null): Promise<void> {
    if (runtimeId && runtimeId !== this.mcpSync?.runtimeId) {
      const attempt = { runtimeId };
      this.mcpSync = attempt;
      this.mcp.syncWarning = '';
      this.dismissedMcpWarning = '';
      try {
        await this.bridge.mcp.syncCredentials(runtimeId);
      } catch (error) {
        if (this.mcpSync !== attempt) return;
        const detail = error instanceof Error ? error.message : 'Could not reach the credential endpoint.';
        this.mcp.syncWarning = `MCP credentials could not be synchronized. ${detail}`;
      }
      if (this.mcpSync !== attempt) return;
    }
    if (!this.disposed && this.runtimeId === runtimeId) await this.mcp.refresh();
  }

  dismissNotice(): void {
    if (!this.statusNotice) this.dismissedMcpWarning = this.mcp.syncWarning;
    this.statusNotice = null;
  }

  private connectionError(error: unknown): void {
    this.connected = false;
    this.notice = { tone: 'err', text: error instanceof Error ? error.message : String(error) };
  }

  private enterWorkspace(workspace: Workspace | null): number {
    this.stopSubscriptions();
    this.workspace = workspace;
    this.canvasRev = 0;
    this.tiles = [];
    this.logBuffers = {};
    this.page.reset();
    this.activeRecordId = null;
    this.pendingConfirmation = null;
    this.saveModuleOpen = false;
    this.actionBusy = false;
    this.copilotOpen = false;
    this.codriverSession.reset();
    this.chatWorkspaceSession.reset();
    this.activity.destroy();
    return ++this.navigation;
  }

  async openModule(moduleId: string, options?: { preserveViewState?: boolean }): Promise<void> {
    const previousSelection = options?.preserveViewState ? this.pageState.selection : undefined;
    const previousRecord = options?.preserveViewState ? this.activeRecordId : null;
    const wasOpen = options?.preserveViewState && this.copilotOpen;
    const navigation = this.enterWorkspace({ kind: 'module', moduleId });
    if (!options?.preserveViewState) this.notice = null;
    this.loading = true;
    try {
      const path = `/modules/${encodeURIComponent(moduleId)}`;
      const result = await this.bridge.request<SurfacesResponse>({
        method: 'POST', path: `${path}/mount`, body: { templateName: moduleId, waitForHydration: true },
      });
      if (navigation !== this.navigation) return;
      if (!result.ok) throw new Error(`Failed to mount ${moduleId}: ${result.error || `HTTP ${result.status}`}`);
      await this.page.load(moduleId, this.viewId);
      if (navigation !== this.navigation) return;
      this.applyProjection(unwrapProjection(result.data));
      const record = this.pageState.activeRecord;
      this.activeRecordId = typeof record === 'string' || typeof record === 'number' ? record : previousRecord;
      const restore: Record<string, unknown> = {};
      if (Array.isArray(previousSelection) && previousSelection.length && !Array.isArray(this.pageState.selection)) restore['/selection'] = previousSelection;
      if (previousRecord !== null && record !== previousRecord) restore['/activeRecord'] = previousRecord;
      if (Object.keys(restore).length) await this.patchPageState(restore);
      if (navigation !== this.navigation) return;
      this.copilotOpen = Boolean(wasOpen);
      this.subscribeWorkspace();
      await this.restoreCoDriver(moduleId);
      if (navigation !== this.navigation) return;
      void this.bridge.request({
        method: 'POST', path: `${path}/presence`,
        body: { clientId: this.viewId, clientKind: 'app', activePageId: 'main' },
      });
    } catch (error) {
      if (navigation === this.navigation) this.notice = { tone: 'err', text: String(error) };
    } finally {
      if (navigation === this.navigation) this.loading = false;
    }
  }

  openNewChat(): void {
    this.enterWorkspace({ kind: 'chat', threadId: null });
    this.loading = false;
    this.notice = null;
  }

  async openChat(threadId: string): Promise<void> {
    const navigation = this.enterWorkspace({ kind: 'chat', threadId });
    this.notice = null;
    this.loading = true;
    try {
      const [snapshot] = await Promise.all([this.chatWorkspaceSession.hydrateFromSnapshot(threadId), this.refreshSurfaces()]);
      if (navigation !== this.navigation) return;
      if (!this.tiles.length && snapshot?.surfaces) this.applyProjection(snapshot.surfaces);
      if (!snapshot) this.notice = { tone: 'warn', text: 'Could not restore this chat transcript.' };
      this.subscribeWorkspace();
    } finally {
      if (navigation === this.navigation) this.loading = false;
    }
  }

  private async restoreCoDriver(moduleId: string): Promise<void> {
    const navigation = this.navigation;
    const threadId = codriverThreadId(moduleId, this.viewId);
    const snapshot = await this.codriverSession.hydrateFromSnapshot(threadId);
    if (navigation !== this.navigation) return;
    if (!snapshot?.summary && !snapshot?.activeRunId && !this.codriverSession.askUser) this.codriverSession.reset();
  }

  private async refreshRecentChats(): Promise<void> {
    const connection = this.connection;
    const result = await this.bridge.request<{ sessions?: RecentChat[] }>({ path: '/sessions?include_archived=false&limit=50' });
    if (connection === this.connection && result.ok && result.data?.sessions) {
      this.recentChats = result.data.sessions.filter((session) => !session.session_id.startsWith('codriver-')).slice(0, 8);
    }
  }

  private async refreshTemplates(): Promise<void> {
    const connection = this.connection;
    const result = await this.bridge.request<{ templates?: ModuleTemplateSummary[] }>({ path: '/canvases/templates' });
    if (connection === this.connection && result.ok && result.data?.templates) this.templates = result.data.templates;
  }

  async saveCanvasAsModule(input: SaveModuleInput): Promise<{ ok: boolean; conflict?: boolean; error?: string }> {
    const path = scopeRoutes(this.workspace)?.saveTemplate;
    if (!path) return { ok: false, error: 'Start a chat and add a tile before saving.' };
    const navigation = this.navigation;
    const result = await this.bridge.request<{ code?: string; detail?: string }>({ method: 'POST', path, body: input });
    if (!result.ok) return {
      ok: false, conflict: result.status === 409 && result.data?.code === 'already_exists',
      error: result.data?.detail || result.error || `Could not save canvas (HTTP ${result.status}).`,
    };
    await this.refreshTemplates();
    if (navigation === this.navigation) {
      this.notice = {
        tone: 'ok', text: `Saved ${input.title}.`,
        action: { label: 'Open module', run: () => void this.openModule(input.name) },
      };
    }
    return { ok: true };
  }

  async refreshSurfaces(): Promise<void> {
    const routes = scopeRoutes(this.workspace);
    if (!routes) return;
    const navigation = this.navigation;
    const result = await this.bridge.request<SurfacesResponse>({ path: routes.surfaces });
    if (result.ok && navigation === this.navigation) this.applyProjection(unwrapProjection(result.data));
  }

  private applyProjection(projection?: ThreadSurfacesProjection): void {
    if (!projection || (typeof projection.canvasRev === 'number' && projection.canvasRev < this.canvasRev)) return;
    if (typeof projection.canvasRev === 'number') this.canvasRev = projection.canvasRev;
    const records = projection.surfaces ?? [];
    this.tiles = normalizeMountedTiles(
      this.workspace?.kind === 'chat' ? records.filter((record) => record.placement === 'canvas') : records,
      projection.layout?.order,
    );
    for (const id of extractLogStreamIds(this.tiles)) void this.loadLogStream(id);
  }

  async patchPageState(patch: Record<string, unknown>): Promise<void> {
    if (this.activeModuleId && await this.page.patch(patch)) this.scheduleSurfaceRefresh(120);
  }

  activateRecord(rowId: string | number | null): void {
    if (!this.activeModuleId) return;
    this.activeRecordId = rowId;
    void this.patchPageState({ '/activeRecord': rowId });
  }

  mirrorSelection(ids: Array<string | number>): void {
    void this.patchPageState({ '/selection': ids });
  }

  updateTileDataModel(instanceId: string, dataModel: Record<string, unknown>): void {
    this.tiles = this.tiles.map((tile) => tile.instanceId === instanceId && tile.surface
      ? { ...tile, surface: { ...tile.surface, dataModel } } : tile);
  }

  async dispatchSurfaceAction(tile: MountedTile, msg: A2UIActionMessage, confirmed?: PendingModuleConfirmation['confirmation']): Promise<void> {
    const path = scopeRoutes(this.workspace)?.surfaceAction;
    if (!path || !tile.surface || this.actionBusy) return;
    const navigation = this.navigation;
    this.actionBusy = true;
    this.notice = null;
    try {
      const result = await this.bridge.request<SurfaceActionResponse>({
        method: 'POST', path,
        body: toIpcPlain({
          instanceId: tile.instanceId, surfaceId: tile.surfaceId, actionId: msg.action.name,
          sourceComponentId: msg.action.sourceComponentId, payload: msg.action.context ?? {},
          dataModel: tile.surface.dataModel, viewId: this.viewId,
          ...(confirmed ? { confirmed: true, confirmationToken: confirmed.confirmationToken, planDigest: confirmed.planDigest ?? undefined } : {}),
        }),
      });
      if (navigation !== this.navigation) return;
      const data = result.data;
      if (data?.code === 'confirmation_required' && data.confirmation) {
        this.pendingConfirmation = { tile, msg, confirmation: data.confirmation };
        return;
      }
      const ok = result.ok && data?.ok !== false;
      const blocked = result.status === 403 || data?.code === 'observe_mode_blocked';
      this.notice = {
        tone: ok ? 'ok' : blocked ? 'warn' : 'err',
        text: data?.detail || data?.message || result.error || `Action "${msg.action.name}" ${ok ? 'completed' : 'failed'}.`,
      };
      if (ok) void this.refreshSurfaces();
      if (this.auditOpen) void this.refreshAudit();
    } catch (error) {
      if (navigation === this.navigation) this.notice = { tone: 'err', text: String(error) };
    } finally {
      if (navigation === this.navigation) this.actionBusy = false;
    }
  }

  async confirmPendingAction(): Promise<void> {
    const pending = this.pendingConfirmation;
    if (!pending) return;
    this.pendingConfirmation = null;
    await this.dispatchSurfaceAction(pending.tile, pending.msg, pending.confirmation);
  }

  cancelPendingAction(): void {
    this.pendingConfirmation = null;
    this.notice = { tone: 'info', text: 'Action cancelled before execution.' };
  }

  async setAutonomyMode(mode: AutonomyMode): Promise<void> {
    const result = await this.bridge.request<{ autonomyMode?: AutonomyMode; autonomyCeiling?: AutonomyMode; mode?: AutonomyMode }>({
      method: 'PUT', path: '/runtime/autonomy', body: { mode },
    });
    const active = result.data?.autonomyMode ?? result.data?.mode;
    if (result.ok && (active === 'observe' || active === 'assist')) this.autonomyMode = active;
    if (result.data?.autonomyCeiling === 'observe' || result.data?.autonomyCeiling === 'assist') this.autonomyCeiling = result.data.autonomyCeiling;
    if (!result.ok && result.error) this.notice = { tone: 'err', text: result.error };
  }

  setLayoutMode(mode: LayoutMode): void { this.layoutMode = mode; }

  toggleCopilot(): void {
    this.copilotOpen = !this.copilotOpen;
    if (this.copilotOpen) this.auditOpen = false;
  }

  toggleAudit(): void {
    this.auditOpen = !this.auditOpen;
    if (this.auditOpen) {
      this.copilotOpen = false;
      void this.refreshAudit();
    }
  }

  async refreshAudit(): Promise<void> {
    const connection = this.connection;
    const entries = await fetchAuditEntries(this.bridge);
    if (entries && connection === this.connection) this.auditEntries = entries;
  }

  async loadLogStream(streamId: string, afterSeq = 0): Promise<void> {
    const navigation = this.navigation;
    const next = await fetchLogStreamBatch(this.bridge, streamId, afterSeq, this.logBuffers[streamId]);
    if (next && navigation === this.navigation) this.logBuffers = { ...this.logBuffers, [streamId]: next };
  }

  async sendCopilotPrompt(prompt: string): Promise<void> {
    const navigation = this.navigation;
    if (!this.activeModuleId || !await this.page.flush() || navigation !== this.navigation) return;
    await this.codriverSession.send(prompt, { forwardedProps: this.forwardedCoDriverProps() });
  }

  private forwardedCoDriverProps() {
    return { ara: { agent: 'console', clientId: this.viewId, coDriver: { ...this.codriverContext.payload } } };
  }

  private handleCanvasCommit(commit: CanvasCommitValue): void {
    const scope = scopeRoutes(this.workspace);
    if (scope && commit && (!commit.threadId || commit.threadId === scope.id)) this.scheduleSurfaceRefresh(40);
  }

  private subscribeWorkspace(): void {
    this.stopSubscriptions();
    const routes = scopeRoutes(this.workspace);
    if (!routes) return;
    const navigation = this.navigation;
    this.stopSse = this.bridge.subscribe(routes.events, (event) => {
      if (navigation !== this.navigation) return;
      if (event.kind === 'open') {
        this.connected = true;
        this.reconnecting = false;
        return;
      }
      if (event.kind === 'error' || event.kind === 'done') {
        this.connected = false;
        this.reconnecting = true;
        this.scheduleReconnect();
        return;
      }
      this.handleBackgroundEvent(event, this.workspace?.kind === 'chat' ? this.chatWorkspaceSession : null);
    });
    if (this.activeModuleId) {
      const id = codriverThreadId(this.activeModuleId, this.viewId);
      this.stopCodriverEvents = this.bridge.subscribe(`/events?thread_id=${encodeURIComponent(id)}`, (event) => {
        if (navigation === this.navigation) this.handleBackgroundEvent(event, this.codriverSession);
      });
    }
  }

  private handleBackgroundEvent(event: AraStreamEvent, session: ChatSession | null): void {
    if (event.kind !== 'event' || !event.data || typeof event.data !== 'object') return;
    const data = event.data as AGUIEvent;
    if (data.name === CANVAS_COMMIT_EVENT_NAME) this.handleCanvasCommit(data.value as CanvasCommitValue);
    else if (data.name === CANVAS_ACTIVITY_EVENT_NAME) this.activity.handle(data.value as CanvasActivityEvent);
    else if (data.name === SESSION_UPDATED_EVENT_NAME) void this.refreshRecentChats();
    else if (session?.threadId && data.type === 'CUSTOM') session.handleEvent(data);
  }

  private stopSubscriptions(): void {
    this.stopSse?.();
    this.stopCodriverEvents?.();
    this.stopSse = this.stopCodriverEvents = null;
    if (this.refreshTimer) clearTimeout(this.refreshTimer);
    this.refreshTimer = null;
  }

  private scheduleReconnect(): void {
    if (this.disposed || this.reconnectTimer) return;
    const delay = Math.min(2000, 300 * 2 ** Math.min(this.reconnectAttempt++, 3));
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      if (!this.disposed) void this.reconcileAfterReconnect();
    }, delay);
  }

  async reconcileAfterReconnect(): Promise<void> {
    await this.syncFromServer();
  }

  private scheduleSurfaceRefresh(delay: number): void {
    if (this.refreshTimer) clearTimeout(this.refreshTimer);
    this.refreshTimer = setTimeout(() => {
      this.refreshTimer = null;
      void this.refreshSurfaces();
    }, delay);
  }
}
