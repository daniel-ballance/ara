/**
 * Canvas co-presence: a stable per-tab `clientId`, viewport reports (`POST /threads/{id}/canvas/presence`),
 * and the peer list per thread from `ara.canvas.presence` (own tab filtered out).
 */
import { postCanvasPresence, type AGUIRequestOptions } from '../agui';
import type { CanvasPresenceEvent, CanvasPresencePeer } from '../types';

const CLIENT_ID_STORAGE_KEY = 'ara.canvas.clientId';
/** Matches the TUI: renew well inside the server's 45s presence lease TTL. */
export const PRESENCE_HEARTBEAT_MS = 15_000;

function randomClientId(): string {
  const uuid = globalThis.crypto?.randomUUID?.();
  return `web-${uuid ?? `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`}`;
}

/** Stable for the lifetime of a browser tab (survives reloads via `sessionStorage`). */
function resolveTabClientId(): string {
  try {
    const stored = globalThis.sessionStorage?.getItem(CLIENT_ID_STORAGE_KEY);
    if (stored) return stored;
    const fresh = randomClientId();
    globalThis.sessionStorage?.setItem(CLIENT_ID_STORAGE_KEY, fresh);
    return fresh;
  } catch {
    return randomClientId();
  }
}

function presenceThreadKey(projectId: string, threadId: string): string {
  return JSON.stringify([projectId, threadId]);
}

export interface CanvasPresenceReport {
  activePageId: string | null;
  focusedInstanceId: string | null;
  leaving?: boolean;
}

export class CanvasPresenceState {
  readonly clientId = resolveTabClientId();
  peersByThread = $state.raw<Record<string, CanvasPresencePeer[]>>({});

  handleEvent(projectId: string, threadId: string, ev: CanvasPresenceEvent): void {
    const peers = Array.isArray(ev?.peers)
      ? ev.peers.filter((peer) => peer && typeof peer.clientId === 'string' && peer.clientId !== this.clientId)
      : [];
    this.peersByThread = { ...this.peersByThread, [presenceThreadKey(projectId, threadId)]: peers };
  }

  peersFor(projectId: string, threadId: string): CanvasPresencePeer[] {
    return this.peersByThread[presenceThreadKey(projectId, threadId)] ?? [];
  }

  report(opts: AGUIRequestOptions, threadId: string, report: CanvasPresenceReport): Promise<void> {
    return postCanvasPresence(opts, threadId, {
      activePageId: report.activePageId,
      focusedInstanceId: report.focusedInstanceId,
      clientId: this.clientId,
      clientKind: 'web',
      leaving: Boolean(report.leaving),
    }).catch(() => {});
  }

  private heartbeat: ReturnType<typeof setInterval> | null = null;

  /** Renew presence every {@link PRESENCE_HEARTBEAT_MS} while Canvas is visible (idempotent). */
  startHeartbeat(tick: () => void): void {
    if (this.heartbeat !== null) return;
    this.heartbeat = setInterval(tick, PRESENCE_HEARTBEAT_MS);
  }

  stopHeartbeat(): void {
    if (this.heartbeat !== null) clearInterval(this.heartbeat);
    this.heartbeat = null;
  }

  get heartbeatActive(): boolean {
    return this.heartbeat !== null;
  }

  clear(): void {
    this.stopHeartbeat();
    this.peersByThread = {};
  }
}
