/**
 * Immutable Canvas tool-confirmation challenges.
 *
 * A challenge captures the exact server-issued `confirmationToken` (bound server-side to the displayed
 * tool + args) together with the request generation that produced it. Confirming submits only that
 * token; stale, dismissed, expired, or off-thread challenges can never resurface.
 */
import type { A2UIActionMessage } from '../a2ui';
import type { SurfaceRecord, ToolConfirmationPayload } from '../protocol/canvas';

export interface PendingToolConfirmation {
  readonly confirmation: Readonly<ToolConfirmationPayload>;
  readonly requestGen: number;
  readonly projectId: string;
  readonly threadId: string;
  readonly instanceId: string;
  readonly surfaceId: string;
  readonly actionId: string;
  readonly sourceComponentId: string;
  readonly action: Readonly<A2UIActionMessage['action']>;
}

const MAX_TIMEOUT_MS = 2_147_483_647;

function deepFreeze<T>(value: T): T {
  if (value && typeof value === 'object' && !Object.isFrozen(value)) {
    Object.freeze(value);
    for (const child of Object.values(value)) deepFreeze(child);
  }
  return value;
}

function msUntil(expiresAt: string | null | undefined, now: number): number | null {
  if (!expiresAt) return null;
  const at = Date.parse(expiresAt);
  return Number.isFinite(at) ? at - now : null;
}

export class CanvasConfirmationState {
  pending = $state.raw<PendingToolConfirmation | null>(null);
  private gen = 0;
  private expiryTimer: ReturnType<typeof setTimeout> | null = null;

  constructor(private readonly onExpired: () => void = () => {}) {}

  /** Register a new surface-action request; only its generation may open the next dialog. */
  begin(): number {
    this.gen += 1;
    return this.gen;
  }

  /**
   * Offer a challenge returned by request `requestGen`. Ignored when a newer request started or the
   * dialog was dismissed/cleared since (stale out-of-order responses), or when already expired.
   */
  offer(requestGen: number, challenge: Omit<PendingToolConfirmation, 'requestGen'>): boolean {
    if (requestGen !== this.gen) return false;
    const remaining = msUntil(challenge.confirmation.expiresAt, Date.now());
    if (remaining !== null && remaining <= 0) {
      this.onExpired();
      return false;
    }
    this.cancelExpiry();
    // `$state.snapshot` deep-clones (unwrapping any reactive proxies) so later edits can't mutate it.
    this.pending = deepFreeze({ ...($state.snapshot(challenge) as typeof challenge), requestGen });
    if (remaining !== null) {
      this.expiryTimer = setTimeout(() => {
        this.expiryTimer = null;
        if (this.pending?.requestGen !== requestGen) return;
        this.clear();
        this.onExpired();
      }, Math.min(remaining, MAX_TIMEOUT_MS));
    }
    return true;
  }

  /** Remove and return the displayed challenge for submission (`null` if none or expired). */
  take(): PendingToolConfirmation | null {
    const pending = this.pending;
    this.clear();
    if (!pending) return null;
    const remaining = msUntil(pending.confirmation.expiresAt, Date.now());
    if (remaining !== null && remaining <= 0) {
      this.onExpired();
      return null;
    }
    return pending;
  }

  /** Dismiss the dialog and invalidate every in-flight challenge request. */
  clear(): void {
    this.gen += 1;
    this.cancelExpiry();
    this.pending = null;
  }

  /** Clear when the challenge belongs to a thread other than the foreground one. */
  clearUnlessThread(projectId: string, threadId: string): void {
    const pending = this.pending;
    if (pending && (pending.projectId !== projectId || pending.threadId !== threadId)) this.clear();
  }

  /** Clear when the challenge's tile was removed or dismissed from this thread's Canvas. */
  clearIfSurfaceGone(projectId: string, threadId: string, surfacesById: Record<string, SurfaceRecord>): void {
    const pending = this.pending;
    if (!pending || pending.projectId !== projectId || pending.threadId !== threadId) return;
    const rec = surfacesById[pending.instanceId];
    if (!rec || rec.placement === 'removed') this.clear();
  }

  private cancelExpiry(): void {
    if (this.expiryTimer !== null) clearTimeout(this.expiryTimer);
    this.expiryTimer = null;
  }
}
