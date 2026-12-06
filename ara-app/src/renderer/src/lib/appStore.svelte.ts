import type { A2UIActionMessage } from '@ara/ui/a2ui';
import type { ThreadSurfacesProjection } from '@ara/ui/protocol/canvas';
import type {
  AraAppBridge,
  AraBridgeStatus,
  AraStreamEvent,
  DeepLinkTarget,
} from '../../../shared/ipc';
import type {
  AuditEntryRecord,
  AutonomyMode,
  CopilotMessage,
  LayoutMode,
  LogBufferState,
  ModuleTemplateSummary,
  PendingModuleConfirmation,
  StatusNotice,
  SurfaceActionResponse,
} from './appTypes';
import { getAraBridge, toIpcPlain } from './bridge';
import { ensureCopilotSession, streamCopilotTurn } from './copilotClient';
import { fetchAuditEntries, fetchLogStreamBatch } from './opsApi';
import { extractLogStreamIds, normalizeMountedTiles, type MountedTile } from './surfaces';

export type {
  AuditEntryRecord,
  AutonomyMode,
  CopilotMessage,
  LayoutMode,
  LogBufferState,
  ModuleTemplateSummary,
  PendingModuleConfirmation,
  StatusNotice,
} from './appTypes';

interface SurfacesResponse {
  ok: boolean;
  surfaces?: ThreadSurfacesProjection;
}

export class AraAppStore {
  private readonly bridge: AraAppBridge;
  private readonly fixedViewId: string | null;
  private stopSse: (() => void) | null = null;
  private stopChat: (() => void) | null = null;
  private stopDeepLinks: (() => void) | null = null;
  private stopEnvListener: (() => void) | null = null;
  private refreshTimer: ReturnType<typeof setTimeout> | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private reconnectAttempt = 0;
  private disposed = false;

  viewId = $state('');
  status = $state<AraBridgeStatus | null>(null);
  runtimeId = $state<string | null>(null);
  canvasRev = $state(0);
  connected = $state(false);
  reconnecting = $state(false);
  loading = $state(false);
  templates = $state<ModuleTemplateSummary[]>([]);
  activeModuleId = $state<string | null>(null);
  activeRecordId = $state<string | number | null>(null);
  tiles = $state<MountedTile[]>([]);
  pageState = $state<Record<string, unknown>>({});
  autonomyMode = $state<AutonomyMode>('assist');
  layoutMode = $state<LayoutMode>('master-detail');
  omnibarOpen = $state(false);
  copilotOpen = $state(false);
  auditOpen = $state(false);
  auditEntries = $state<AuditEntryRecord[]>([]);
  logBuffers = $state<Record<string, LogBufferState>>({});
  pendingConfirmation = $state<PendingModuleConfirmation | null>(null);
  notice = $state<StatusNotice | null>(null);
  actionBusy = $state(false);
  copilotThreadId = $state<string | null>(null);
  copilotMessages = $state<CopilotMessage[]>([]);
  copilotStreaming = $state(false);

  activeRoute = $derived.by(() => {
    const envPrefix =
      this.status?.activeEnv && this.status.activeEnv !== 'local'
        ? `env/${this.status.activeEnv}/`
        : '';
    if (!this.activeModuleId) return `${envPrefix}home`;
    if (this.activeRecordId !== null && this.activeRecordId !== '') {
      return `${envPrefix}module/${this.activeModuleId}/record/${String(this.activeRecordId)}`;
    }
    return `${envPrefix}module/${this.activeModuleId}`;
  });

  selectedCount = $derived.by(() => {
    const sel = this.pageState.selection;
    return Array.isArray(sel) ? sel.length : 0;
  });

  constructor(bridge?: AraAppBridge, viewId?: string) {
    this.bridge = bridge ?? getAraBridge();
    this.fixedViewId = viewId ?? null;
    this.viewId = viewId ?? `win-${Math.random().toString(36).slice(2, 10)}`;
  }

  destroy(): void {
    this.disposed = true;
    this.stopSse?.();
    this.stopChat?.();
    this.stopDeepLinks?.();
    this.stopEnvListener?.();
    this.stopSse = this.stopChat = this.stopDeepLinks = this.stopEnvListener = null;
    if (this.refreshTimer) clearTimeout(this.refreshTimer);
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    this.refreshTimer = this.reconnectTimer = null;
  }

  async bootstrap(): Promise<void> {
    this.loading = true;
    this.notice = null;
    try {
      this.stopDeepLinks?.();
      this.stopDeepLinks = this.bridge.onDeepLink((target) => {
        void this.handleDeepLink(target);
      });
      this.stopEnvListener?.();
      this.stopEnvListener = this.bridge.onEnvironmentChanged((nextStatus) => {
        const changed =
          this.status?.serverUrl !== nextStatus.serverUrl ||
          this.status?.activeEnv !== nextStatus.activeEnv;
        this.status = nextStatus;
        if (changed) void this.syncFromServer();
      });

      const status = await this.bridge.getStatus();
      this.status = status;
      if (!this.fixedViewId && status.windowId) {
        this.viewId = status.windowId;
      }
      await this.syncFromServer();
      if (status.initialDeepLink) {
        await this.handleDeepLink(status.initialDeepLink);
      } else if (status.initialRecord && this.activeModuleId) {
        this.activateRecord(this.parseRecordId(status.initialRecord));
      }
    } catch (err) {
      this.connected = false;
      this.notice = {
        tone: 'err',
        text: err instanceof Error ? err.message : 'Failed to initialize Ara Console.',
      };
    } finally {
      this.loading = false;
    }
  }

  async connect(
    serverUrl: string,
    token?: string,
    clearToken = false,
    envName?: string,
    label?: string,
  ): Promise<void> {
    this.loading = true;
    this.notice = null;
    try {
      this.status = await this.bridge.setConnection({
        envName,
        label,
        serverUrl,
        token: token?.trim() ? token.trim() : undefined,
        clearToken,
      });
      await this.syncFromServer();
    } catch (err) {
      this.connected = false;
      this.notice = {
        tone: 'err',
        text: err instanceof Error ? err.message : 'Connection update failed.',
      };
    } finally {
      this.loading = false;
    }
  }

  async switchEnvironment(envName: string): Promise<void> {
    this.loading = true;
    this.notice = null;
    try {
      this.status = await this.bridge.switchEnvironment(envName);
      this.activeRecordId = null;
      this.pageState = {};
      await this.syncFromServer();
      this.notice = { tone: 'info', text: `Switched to environment "${envName}".` };
    } catch (err) {
      this.notice = {
        tone: 'err',
        text: err instanceof Error ? err.message : `Failed to switch environment "${envName}".`,
      };
    } finally {
      this.loading = false;
    }
  }

  async tearOutModule(moduleId?: string | null, recordId?: string | number | null): Promise<void> {
    const targetMod = moduleId ?? this.activeModuleId;
    const targetRec = recordId !== undefined ? recordId : this.activeRecordId;
    const res = await this.bridge.openWindow({
      moduleId: targetMod ?? undefined,
      recordId: targetRec !== null && targetRec !== undefined ? String(targetRec) : undefined,
    });
    if (res.ok) {
      this.notice = { tone: 'info', text: `Opened window ${res.windowId} for ${targetMod || 'console'}.` };
    }
  }

  async handleDeepLink(target: DeepLinkTarget): Promise<void> {
    if (target.env && this.status && target.env !== this.status.activeEnv) {
      if (this.status.environments.some((e) => e.name === target.env)) {
        await this.switchEnvironment(target.env);
      }
    }
    if (target.moduleId && target.moduleId !== this.activeModuleId) {
      await this.openModule(target.moduleId);
    }
    if (target.recordId !== null && target.recordId !== undefined && target.recordId !== '') {
      this.activateRecord(this.parseRecordId(target.recordId));
    }
    this.notice = {
      tone: 'info',
      text: `Navigated via ara:// deep link to ${this.activeRoute} (review only; no actions executed).`,
    };
  }

  private parseRecordId(raw: string): string | number {
    return /^\d+$/.test(raw) ? Number(raw) : raw;
  }

  private async syncFromServer(): Promise<void> {
    const health = await this.bridge.request<{ status?: string; runtimeId?: string }>({ path: '/health' });
    if (!health.ok) {
      this.connected = false;
      this.notice = {
        tone: 'err',
        text: `Cannot reach Ara server (${health.error || `HTTP ${health.status}`}).`,
      };
      this.scheduleReconnect();
      return;
    }
    this.connected = true;
    this.reconnecting = false;
    this.reconnectAttempt = 0;
    const nextRuntimeId = health.data?.runtimeId ?? null;
    const runtimeChanged = Boolean(this.runtimeId && nextRuntimeId && this.runtimeId !== nextRuntimeId);
    this.runtimeId = nextRuntimeId;

    const [autoRes, tplRes] = await Promise.all([
      this.bridge.request<{ autonomyMode?: AutonomyMode; mode?: AutonomyMode }>({ path: '/runtime/autonomy' }),
      this.bridge.request<{ templates?: ModuleTemplateSummary[] }>({ path: '/canvases/templates' }),
    ]);
    const loadedMode = autoRes.data?.autonomyMode ?? autoRes.data?.mode;
    if (autoRes.ok && (loadedMode === 'observe' || loadedMode === 'assist')) {
      this.autonomyMode = loadedMode;
    }
    if (tplRes.ok && Array.isArray(tplRes.data?.templates)) {
      this.templates = tplRes.data.templates;
    }

    const startMod = this.status?.startModule;
    const initial =
      this.activeModuleId ||
      (startMod && this.templates.find((t) => t.name === startMod)?.name) ||
      this.templates.find((t) => t.kind === 'live_module')?.name ||
      this.templates[0]?.name ||
      null;
    if (initial) {
      await this.openModule(initial, { preserveViewState: runtimeChanged || Boolean(this.activeModuleId) });
    }
  }

  async openModule(moduleId: string, options?: { preserveViewState?: boolean }): Promise<void> {
    this.loading = true;
    if (!options?.preserveViewState) {
      this.notice = null;
      this.pendingConfirmation = null;
    }
    const prevSelection = options?.preserveViewState ? this.pageState.selection : undefined;
    const prevRecord = options?.preserveViewState ? this.activeRecordId : null;
    try {
      const mountRes = await this.bridge.request<SurfacesResponse>({
        method: 'POST',
        path: `/modules/${encodeURIComponent(moduleId)}/mount`,
        body: { templateName: moduleId, waitForHydration: true },
      });
      if (!mountRes.ok || !mountRes.data) {
        this.notice = {
          tone: 'err',
          text: `Failed to mount module "${moduleId}": ${mountRes.error || `HTTP ${mountRes.status}`}`,
        };
        return;
      }
      this.activeModuleId = moduleId;
      this.activeRecordId = prevRecord;
      this.applyProjection(mountRes.data.surfaces);
      await this.loadPageState(moduleId);

      if (options?.preserveViewState) {
        const restorePatch: Record<string, unknown> = {};
        if (Array.isArray(prevSelection) && prevSelection.length > 0 && !Array.isArray(this.pageState.selection)) {
          restorePatch['/selection'] = prevSelection;
        }
        if (prevRecord !== null && this.pageState.activeRecord !== prevRecord) {
          restorePatch['/activeRecord'] = prevRecord;
        }
        if (Object.keys(restorePatch).length > 0) {
          await this.patchPageState(restorePatch);
        }
      }

      this.subscribeModuleEvents(moduleId);
      void this.bridge.request({
        method: 'POST',
        path: `/modules/${encodeURIComponent(moduleId)}/presence`,
        body: { clientId: this.viewId, clientKind: 'other', activePageId: 'main' },
      });
      void this.refreshLogStreamsForTiles();
    } finally {
      this.loading = false;
    }
  }

  async refreshSurfaces(): Promise<void> {
    if (!this.activeModuleId) return;
    const res = await this.bridge.request<SurfacesResponse>({
      path: `/modules/${encodeURIComponent(this.activeModuleId)}/surfaces`,
    });
    if (res.ok && res.data?.surfaces) {
      this.applyProjection(res.data.surfaces);
      void this.refreshLogStreamsForTiles();
    }
  }

  private applyProjection(proj?: ThreadSurfacesProjection): void {
    if (!proj) return;
    if (typeof proj.canvasRev === 'number') this.canvasRev = proj.canvasRev;
    this.tiles = normalizeMountedTiles(proj.surfaces ?? [], proj.layout?.order);
  }

  private async loadPageState(moduleId: string): Promise<void> {
    const scopeId = encodeURIComponent(`mod:${moduleId}`);
    const res = await this.bridge.request<{ pageState?: { data?: Record<string, unknown> } }>({
      path: `/scopes/${scopeId}/views/${encodeURIComponent(this.viewId)}/page-state`,
    });
    this.pageState = res.ok && res.data?.pageState?.data ? res.data.pageState.data : {};
  }

  async patchPageState(patch: Record<string, unknown>): Promise<void> {
    if (!this.activeModuleId) return;
    // Speed 0 optimistic update so rapid consecutive UI clicks never drop state before HTTP returns.
    const optimistic = { ...this.pageState };
    for (const [ptr, val] of Object.entries(patch)) {
      const key = ptr.startsWith('/') ? ptr.slice(1) : ptr;
      if (key && !key.includes('/')) {
        optimistic[key] = val;
      }
    }
    this.pageState = optimistic;

    const scopeId = encodeURIComponent(`mod:${this.activeModuleId}`);
    const res = await this.bridge.request<{ pageState?: { data?: Record<string, unknown> } }>({
      method: 'PATCH',
      path: `/scopes/${scopeId}/views/${encodeURIComponent(this.viewId)}/page-state`,
      body: toIpcPlain({ patch, writer: 'user' }),
    });
    if (!res.ok) {
      this.notice = { tone: 'err', text: `Failed to update page state: ${res.error || `HTTP ${res.status}`}` };
      return;
    }
    if (res.data?.pageState?.data) {
      this.pageState = res.data.pageState.data;
      this.scheduleSurfaceRefresh(120);
    }
  }

  activateRecord(rowId: string | number | null): void {
    this.activeRecordId = rowId;
    void this.patchPageState({ '/activeRecord': rowId });
  }

  mirrorSelection(ids: Array<string | number>): void {
    void this.patchPageState({ '/selection': ids });
  }

  updateTileDataModel(instanceId: string, nextDataModel: Record<string, unknown>): void {
    this.tiles = this.tiles.map((tile) =>
      tile.instanceId === instanceId && tile.surface
        ? { ...tile, surface: { ...tile.surface, dataModel: nextDataModel } }
        : tile,
    );
  }

  async dispatchSurfaceAction(tile: MountedTile, msg: A2UIActionMessage): Promise<void> {
    if (!this.activeModuleId || !tile.surface) return;
    this.actionBusy = true;
    this.notice = null;
    try {
      const res = await this.bridge.request<SurfaceActionResponse>({
        method: 'POST',
        path: `/modules/${encodeURIComponent(this.activeModuleId)}/surface-action`,
        body: toIpcPlain({
          instanceId: tile.instanceId,
          surfaceId: tile.surfaceId,
          actionId: msg.action.name,
          sourceComponentId: msg.action.sourceComponentId,
          payload: msg.action.context ?? {},
          dataModel: tile.surface.dataModel,
          viewId: this.viewId,
        }),
      });
      this.handleActionResult(tile, msg, res);
    } catch (err) {
      this.notice = { tone: 'err', text: err instanceof Error ? err.message : 'Surface action failed.' };
    } finally {
      this.actionBusy = false;
    }
  }

  async confirmPendingAction(): Promise<void> {
    const pending = this.pendingConfirmation;
    if (!pending || !this.activeModuleId || !pending.tile.surface) return;
    this.pendingConfirmation = null;
    this.actionBusy = true;
    try {
      const res = await this.bridge.request<SurfaceActionResponse>({
        method: 'POST',
        path: `/modules/${encodeURIComponent(this.activeModuleId)}/surface-action`,
        body: toIpcPlain({
          instanceId: pending.tile.instanceId,
          surfaceId: pending.tile.surfaceId,
          actionId: pending.msg.action.name,
          sourceComponentId: pending.msg.action.sourceComponentId,
          payload: pending.msg.action.context ?? {},
          dataModel: pending.tile.surface.dataModel,
          viewId: this.viewId,
          confirmed: true,
          confirmationToken: pending.confirmation.confirmationToken,
          planDigest: pending.confirmation.planDigest ?? undefined,
        }),
      });
      this.handleActionResult(pending.tile, pending.msg, res);
    } catch (err) {
      this.notice = { tone: 'err', text: err instanceof Error ? err.message : 'Action confirmation failed.' };
    } finally {
      this.actionBusy = false;
    }
  }

  cancelPendingAction(): void {
    this.pendingConfirmation = null;
    this.notice = { tone: 'info', text: 'Action cancelled before execution.' };
  }

  private handleActionResult(
    tile: MountedTile,
    msg: A2UIActionMessage,
    res: { ok: boolean; status: number; data: SurfaceActionResponse | null; error?: string },
  ): void {
    const data = res.data;
    if (data?.code === 'confirmation_required' && data.confirmation) {
      this.pendingConfirmation = { tile, msg, confirmation: data.confirmation };
      return;
    }
    if (res.status === 403 || data?.code === 'observe_mode_blocked') {
      this.notice = {
        tone: 'warn',
        text: data?.detail || res.error || 'Action blocked in Observe mode — switch to Assist mode to execute mutations.',
      };
      if (this.auditOpen) void this.refreshAudit();
      return;
    }
    if (!res.ok || data?.ok === false) {
      this.notice = { tone: 'err', text: data?.detail || data?.message || res.error || `Action "${msg.action.name}" failed.` };
      if (this.auditOpen) void this.refreshAudit();
      return;
    }
    this.notice = { tone: 'ok', text: data?.message || `Action "${msg.action.name}" completed.` };
    void this.refreshSurfaces();
    if (this.auditOpen) void this.refreshAudit();
  }

  async setAutonomyMode(mode: AutonomyMode): Promise<void> {
    const res = await this.bridge.request<{ autonomyMode?: AutonomyMode; mode?: AutonomyMode }>({
      method: 'PUT',
      path: '/runtime/autonomy',
      body: { mode },
    });
    const nextMode = res.data?.autonomyMode ?? res.data?.mode;
    if (res.ok && (nextMode === 'observe' || nextMode === 'assist')) {
      this.autonomyMode = nextMode;
      this.notice = {
        tone: nextMode === 'observe' ? 'warn' : 'info',
        text:
          nextMode === 'observe'
            ? 'Observe mode enabled — mutating actions are blocked.'
            : 'Assist mode enabled — guarded actions require preview and confirmation.',
      };
    }
  }

  setLayoutMode(mode: LayoutMode): void {
    this.layoutMode = mode;
  }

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
    const entries = await fetchAuditEntries(this.bridge, 80);
    if (entries) this.auditEntries = entries;
  }

  async loadLogStream(streamId: string, afterSeq = 0): Promise<void> {
    const next = await fetchLogStreamBatch(this.bridge, streamId, afterSeq, this.logBuffers[streamId]);
    if (next) this.logBuffers = { ...this.logBuffers, [streamId]: next };
  }

  private async refreshLogStreamsForTiles(): Promise<void> {
    await Promise.all(extractLogStreamIds(this.tiles).map((id) => this.loadLogStream(id, 0)));
  }

  async sendCopilotPrompt(prompt: string): Promise<void> {
    const text = prompt.trim();
    if (!text || this.copilotStreaming) return;
    this.copilotThreadId = await ensureCopilotSession(
      this.bridge,
      this.copilotThreadId,
      this.activeModuleId || 'console',
    );
    if (!this.copilotThreadId) {
      this.notice = { tone: 'err', text: 'Failed to start Copilot session.' };
      return;
    }
    const userMsgId = `u-${Date.now()}`;
    const assistantMsgId = `a-${Date.now()}`;
    this.copilotMessages = [
      ...this.copilotMessages,
      { id: userMsgId, role: 'user', text },
      { id: assistantMsgId, role: 'assistant', text: '' },
    ];
    this.copilotStreaming = true;
    const contextHeader = `[Context: route=${this.activeRoute}, autonomy=${this.autonomyMode}, selected=${this.selectedCount}]\n`;
    this.stopChat?.();
    this.stopChat = streamCopilotTurn({
      bridge: this.bridge,
      threadId: this.copilotThreadId,
      userMsgId,
      promptWithContext: `${contextHeader}${text}`,
      onDelta: (delta) => {
        this.copilotMessages = this.copilotMessages.map((m) =>
          m.id === assistantMsgId ? { ...m, text: m.text + delta } : m,
        );
      },
      onError: (message) => {
        this.copilotMessages = this.copilotMessages.map((m) =>
          m.id === assistantMsgId ? { ...m, text: message } : m,
        );
      },
      onDone: () => {
        this.copilotStreaming = false;
      },
    });
  }

  private subscribeModuleEvents(moduleId: string): void {
    this.stopSse?.();
    const tid = encodeURIComponent(`mod:${moduleId}`);
    this.stopSse = this.bridge.subscribe(`/events?thread_id=${tid}`, (ev: AraStreamEvent) => {
      if (ev.kind === 'open') {
        this.connected = true;
        this.reconnecting = false;
        this.reconnectAttempt = 0;
        return;
      }
      if (ev.kind === 'error' || ev.kind === 'done') {
        if (this.disposed) return;
        this.connected = false;
        this.reconnecting = true;
        this.scheduleReconnect();
        return;
      }
      if (ev.kind !== 'event' || !ev.data || typeof ev.data !== 'object') return;
      if ((ev.data as Record<string, unknown>).name === 'ara.canvas.commit') {
        this.scheduleSurfaceRefresh(40);
      }
    });
  }

  private scheduleReconnect(): void {
    if (this.disposed || this.reconnectTimer) return;
    const delay = Math.min(2000, 300 * 2 ** Math.min(this.reconnectAttempt, 3));
    this.reconnectAttempt += 1;
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      if (!this.disposed) void this.reconcileAfterReconnect();
    }, delay);
  }

  async reconcileAfterReconnect(): Promise<void> {
    const health = await this.bridge.request<{ status?: string; runtimeId?: string }>({ path: '/health' });
    if (!health.ok) {
      this.connected = false;
      this.reconnecting = true;
      this.scheduleReconnect();
      return;
    }
    const nextRuntimeId = health.data?.runtimeId ?? null;
    const restarted = Boolean(this.runtimeId && nextRuntimeId && this.runtimeId !== nextRuntimeId);
    this.runtimeId = nextRuntimeId;
    this.connected = true;
    this.reconnecting = false;
    this.reconnectAttempt = 0;
    if (this.activeModuleId) {
      if (restarted) {
        await this.openModule(this.activeModuleId, { preserveViewState: true });
      } else {
        await this.refreshSurfaces();
        this.subscribeModuleEvents(this.activeModuleId);
      }
    }
  }

  private scheduleSurfaceRefresh(delayMs: number): void {
    if (this.refreshTimer) clearTimeout(this.refreshTimer);
    this.refreshTimer = setTimeout(() => {
      this.refreshTimer = null;
      void this.refreshSurfaces();
    }, delayMs);
  }
}
