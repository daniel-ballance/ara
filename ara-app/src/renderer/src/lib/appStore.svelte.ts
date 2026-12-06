import type { A2UIActionMessage } from '@ara/ui/a2ui';
import type {
  ThreadSurfacesProjection,
  ToolConfirmationPayload,
} from '@ara/ui/protocol/canvas';
import type { AraAppBridge, AraBridgeStatus, AraStreamEvent } from '../../../shared/ipc';
import { getAraBridge, toIpcPlain } from './bridge';
import { normalizeMountedTiles, type MountedTile } from './surfaces';

export type LayoutMode = 'dashboard' | 'master-detail';
export type AutonomyMode = 'observe' | 'assist';

export interface ModuleTemplateSummary {
  name: string;
  title: string;
  description: string;
  kind?: string;
  tags?: string[];
}

export interface PendingModuleConfirmation {
  tile: MountedTile;
  msg: A2UIActionMessage;
  confirmation: ToolConfirmationPayload;
}

export interface StatusNotice {
  tone: 'info' | 'ok' | 'warn' | 'err';
  text: string;
}

export interface CopilotMessage {
  id: string;
  role: 'user' | 'assistant';
  text: string;
}

interface MountResponse {
  ok: boolean;
  surfaces?: ThreadSurfacesProjection;
}

interface SurfacesResponse {
  ok: boolean;
  surfaces?: ThreadSurfacesProjection;
}

interface SurfaceActionResponse {
  ok?: boolean;
  code?: string;
  detail?: string;
  message?: string;
  confirmation?: ToolConfirmationPayload;
  result?: Record<string, unknown>;
}

export class AraAppStore {
  readonly viewId: string;
  private readonly bridge: AraAppBridge;
  private stopSse: (() => void) | null = null;
  private stopChat: (() => void) | null = null;
  private refreshTimer: ReturnType<typeof setTimeout> | null = null;

  status = $state<AraBridgeStatus | null>(null);
  connected = $state(false);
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
  pendingConfirmation = $state<PendingModuleConfirmation | null>(null);
  notice = $state<StatusNotice | null>(null);
  actionBusy = $state(false);

  copilotThreadId = $state<string | null>(null);
  copilotMessages = $state<CopilotMessage[]>([]);
  copilotStreaming = $state(false);

  activeRoute = $derived.by(() => {
    if (!this.activeModuleId) return 'home';
    if (this.activeRecordId !== null && this.activeRecordId !== '') {
      return `module/${this.activeModuleId}/record/${String(this.activeRecordId)}`;
    }
    return `module/${this.activeModuleId}`;
  });

  selectedCount = $derived.by(() => {
    const sel = this.pageState.selection;
    return Array.isArray(sel) ? sel.length : 0;
  });

  constructor(bridge?: AraAppBridge, viewId?: string) {
    this.bridge = bridge ?? getAraBridge();
    this.viewId = viewId ?? `win-${Math.random().toString(36).slice(2, 10)}`;
  }

  destroy(): void {
    this.stopSse?.();
    this.stopSse = null;
    this.stopChat?.();
    this.stopChat = null;
    if (this.refreshTimer) {
      clearTimeout(this.refreshTimer);
      this.refreshTimer = null;
    }
  }

  async bootstrap(): Promise<void> {
    this.loading = true;
    this.notice = null;
    try {
      this.status = await this.bridge.getStatus();
      await this.syncFromServer();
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

  async connect(serverUrl: string, token?: string, clearToken = false): Promise<void> {
    this.loading = true;
    this.notice = null;
    try {
      this.status = await this.bridge.setConnection({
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

  private async syncFromServer(): Promise<void> {
    const health = await this.bridge.request<{ status?: string }>({ path: '/health' });
    if (!health.ok) {
      this.connected = false;
      this.notice = {
        tone: 'err',
        text: `Cannot reach Ara server (${health.error || `HTTP ${health.status}`}).`,
      };
      return;
    }
    this.connected = true;

    const [autoRes, tplRes] = await Promise.all([
      this.bridge.request<{ autonomyMode?: AutonomyMode; mode?: AutonomyMode }>({
        path: '/runtime/autonomy',
      }),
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
      (startMod && this.templates.find((t) => t.name === startMod)?.name) ||
      this.activeModuleId ||
      this.templates.find((t) => t.kind === 'live_module')?.name ||
      this.templates[0]?.name ||
      null;
    if (initial) {
      await this.openModule(initial);
    }
  }

  async openModule(moduleId: string): Promise<void> {
    this.loading = true;
    this.notice = null;
    this.pendingConfirmation = null;
    try {
      const mountRes = await this.bridge.request<MountResponse>({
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
      this.activeRecordId = null;
      this.applyProjection(mountRes.data.surfaces);
      await this.loadPageState(moduleId);
      this.subscribeModuleEvents(moduleId);
      void this.bridge.request({
        method: 'POST',
        path: `/modules/${encodeURIComponent(moduleId)}/presence`,
        body: { clientId: this.viewId, clientKind: 'other', activePageId: 'main' },
      });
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
    }
  }

  private applyProjection(proj?: ThreadSurfacesProjection): void {
    if (!proj) return;
    this.tiles = normalizeMountedTiles(proj.surfaces ?? [], proj.layout?.order);
  }

  private async loadPageState(moduleId: string): Promise<void> {
    const scopeId = encodeURIComponent(`mod:${moduleId}`);
    const res = await this.bridge.request<{ pageState?: { data?: Record<string, unknown> } }>({
      path: `/scopes/${scopeId}/views/${encodeURIComponent(this.viewId)}/page-state`,
    });
    if (res.ok && res.data?.pageState?.data) {
      this.pageState = res.data.pageState.data;
    } else {
      this.pageState = {};
    }
  }

  async patchPageState(patch: Record<string, unknown>): Promise<void> {
    if (!this.activeModuleId) return;
    const scopeId = encodeURIComponent(`mod:${this.activeModuleId}`);
    const res = await this.bridge.request<{ pageState?: { data?: Record<string, unknown> } }>({
      method: 'PATCH',
      path: `/scopes/${scopeId}/views/${encodeURIComponent(this.viewId)}/page-state`,
      body: toIpcPlain({ patch, writer: 'user' }),
    });
    if (!res.ok) {
      this.notice = {
        tone: 'err',
        text: `Failed to update page state: ${res.error || `HTTP ${res.status}`}`,
      };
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
      tile.instanceId === instanceId
        ? { ...tile, surface: { ...tile.surface, dataModel: nextDataModel } }
        : tile,
    );
  }

  async dispatchSurfaceAction(tile: MountedTile, msg: A2UIActionMessage): Promise<void> {
    if (!this.activeModuleId) return;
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
      this.notice = {
        tone: 'err',
        text: err instanceof Error ? err.message : 'Surface action failed.',
      };
    } finally {
      this.actionBusy = false;
    }
  }

  async confirmPendingAction(): Promise<void> {
    const pending = this.pendingConfirmation;
    if (!pending || !this.activeModuleId) return;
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
      this.notice = {
        tone: 'err',
        text: err instanceof Error ? err.message : 'Action confirmation failed.',
      };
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
      return;
    }
    if (!res.ok || data?.ok === false) {
      this.notice = {
        tone: 'err',
        text: data?.detail || data?.message || res.error || `Action "${msg.action.name}" failed.`,
      };
      return;
    }
    this.notice = {
      tone: 'ok',
      text: data?.message || `Action "${msg.action.name}" completed.`,
    };
    void this.refreshSurfaces();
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
  }

  async sendCopilotPrompt(prompt: string): Promise<void> {
    const text = prompt.trim();
    if (!text || this.copilotStreaming) return;
    if (!this.copilotThreadId) {
      const sess = await this.bridge.request<{ session_id?: string; id?: string }>({
        method: 'POST',
        path: '/sessions',
        body: { title: `Copilot (${this.activeModuleId || 'console'})` },
      });
      this.copilotThreadId = sess.data?.session_id || sess.data?.id || null;
      if (!this.copilotThreadId) {
        this.notice = { tone: 'err', text: 'Failed to start Copilot session.' };
        return;
      }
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
    this.stopChat = this.bridge.streamChat(
      {
        threadId: this.copilotThreadId,
        runId: `run-${Date.now()}`,
        state: {},
        messages: [{ id: userMsgId, role: 'user', content: `${contextHeader}${text}` }],
        tools: [],
        context: [],
        forwardedProps: {},
      },
      (ev: AraStreamEvent) => {
        if (ev.kind === 'event' && ev.data && typeof ev.data === 'object') {
          const rec = ev.data as Record<string, unknown>;
          if (rec.type === 'TEXT_MESSAGE_CONTENT' && typeof rec.delta === 'string') {
            this.copilotMessages = this.copilotMessages.map((m) =>
              m.id === assistantMsgId ? { ...m, text: m.text + rec.delta } : m,
            );
          } else if (rec.type === 'RUN_ERROR' && typeof rec.message === 'string') {
            this.copilotMessages = this.copilotMessages.map((m) =>
              m.id === assistantMsgId ? { ...m, text: `Error: ${rec.message}` } : m,
            );
          }
        } else if (ev.kind === 'error') {
          this.copilotMessages = this.copilotMessages.map((m) =>
            m.id === assistantMsgId ? { ...m, text: ev.error || 'Stream error.' } : m,
          );
          this.copilotStreaming = false;
        } else if (ev.kind === 'done') {
          this.copilotStreaming = false;
        }
      },
    );
  }

  private subscribeModuleEvents(moduleId: string): void {
    this.stopSse?.();
    const tid = encodeURIComponent(`mod:${moduleId}`);
    this.stopSse = this.bridge.subscribe(`/events?thread_id=${tid}`, (ev: AraStreamEvent) => {
      if (ev.kind !== 'event' || !ev.data || typeof ev.data !== 'object') return;
      const rec = ev.data as Record<string, unknown>;
      if (rec.name === 'ara.canvas.commit') {
        this.scheduleSurfaceRefresh(40);
      }
    });
  }

  private scheduleSurfaceRefresh(delayMs: number): void {
    if (this.refreshTimer) clearTimeout(this.refreshTimer);
    this.refreshTimer = setTimeout(() => {
      this.refreshTimer = null;
      void this.refreshSurfaces();
    }, delayMs);
  }
}
