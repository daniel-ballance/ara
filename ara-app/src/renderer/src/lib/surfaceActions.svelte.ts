import type { A2UIActionMessage } from '@ara/ui/a2ui';
import { CanvasConfirmationState } from '@ara/ui/canvas-confirmation';
import type { ToolConfirmationPayload } from '@ara/ui/protocol/canvas';
import { buildSurfaceAction, decodeSurfaceAction } from '@ara/ui/protocol/surfaceActions';
import type { AraAppBridge } from '../../../shared/ipc';
import type { AraAppStore } from './appStore.svelte';
import { toIpcPlain } from './bridge';
import { scopeRoutes } from './scopeRoutes';
import type { MountedTile } from './surfaces';

type Host = Pick<AraAppStore, 'workspace' | 'viewId' | 'tiles' | 'notice' | 'auditOpen' | 'refreshAudit' | 'refreshSurfaces'>;

export class DesktopSurfaceActions {
  busy = $state(false);
  private generation = 0;
  private readonly confirmations = new CanvasConfirmationState(() => {
    this.host.notice = { tone: 'warn', text: 'Confirmation expired. Select the action again.' };
  });

  constructor(private readonly bridge: AraAppBridge, private readonly host: Host) {}

  get pending() { return this.confirmations.pending; }

  reset(): void {
    this.generation++;
    this.busy = false;
    this.confirmations.clear();
  }

  private tileFor(instanceId: string, surfaceId: string) {
    return this.host.tiles.find((tile) => tile.instanceId === instanceId && tile.surfaceId === surfaceId && tile.surface);
  }

  clearIfTileGone(): void {
    const pending = this.pending;
    if (pending && !this.tileFor(pending.instanceId, pending.surfaceId)) this.confirmations.clear();
  }

  cancel(): void {
    this.confirmations.clear();
    this.host.notice = { tone: 'info', text: 'Action cancelled before execution.' };
  }

  async confirm(): Promise<void> {
    const pending = this.confirmations.take();
    if (!pending || pending.projectId !== this.host.viewId ||
        pending.threadId !== scopeRoutes(this.host.workspace)?.surfaceAction) return;
    const tile = this.tileFor(pending.instanceId, pending.surfaceId);
    if (tile) await this.send(tile, pending.action, pending.confirmation);
  }

  async send(tile: MountedTile, action: A2UIActionMessage['action'], approval?: ToolConfirmationPayload): Promise<void> {
    const path = scopeRoutes(this.host.workspace)?.surfaceAction;
    if (!path || !tile.surface || this.busy || this.pending) return;
    const generation = this.generation;
    const requestGen = this.confirmations.begin();
    const { instanceId, surfaceId } = tile;
    const { name: actionId, sourceComponentId, timestamp } = action;
    const viewId = this.host.viewId;
    this.busy = true;
    this.host.notice = null;
    try {
      const body = buildSurfaceAction({
        instanceId, surfaceId, actionId, sourceComponentId, viewId,
        payload: action.context, dataModel: tile.surface.dataModel,
      }, approval);
      const result = await this.bridge.request({ method: 'POST', path, body: toIpcPlain(body) });
      if (generation !== this.generation || viewId !== this.host.viewId ||
          path !== scopeRoutes(this.host.workspace)?.surfaceAction) return;
      if (!result.ok) {
        this.host.notice = { tone: result.status === 403 ? 'warn' : 'err', text: result.error || `HTTP ${result.status}` };
      } else {
        const response = decodeSurfaceAction(result.data, body);
        if (response.kind === 'confirmation') {
          if (!this.tileFor(instanceId, surfaceId)) return;
          // The desktop scope is a window and its exact module or thread route.
          this.confirmations.offer(requestGen, {
            projectId: viewId, threadId: path, instanceId, surfaceId, actionId, sourceComponentId,
            action: { name: actionId, surfaceId, sourceComponentId, timestamp, context: {} },
            confirmation: response.confirmation,
          });
          return;
        }
        if (response.kind === 'success') {
          this.host.notice = { tone: 'ok', text: response.message || `Action "${actionId}" completed.` };
          void this.host.refreshSurfaces();
        } else {
          this.host.notice = { tone: response.code === 'observe_mode_blocked' ? 'warn' : 'err', text: response.message };
        }
      }
      if (this.host.auditOpen) void this.host.refreshAudit();
    } catch (error) {
      if (generation === this.generation) this.host.notice = { tone: 'err', text: String(error) };
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }
}
