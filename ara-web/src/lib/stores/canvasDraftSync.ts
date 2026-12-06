/**
 * Wires the per-surface `DraftSyncQueue` to the HTTP API and to each thread's dirty-path bookkeeping:
 * batches are tagged on send and acknowledged per `clientMutationId`. Transient failures (network,
 * 5xx, 408/429) are re-queued with bounded backoff; permanent 4xx rejections are rolled back and the
 * tile is resynced so stale dirty pointers never mask future server/agent updates.
 */
import { HttpStatusError, UnauthorizedError } from '../agui';
import { patchThreadSurfaceData } from '../api/canvas';
import { reqOptsFor } from './connection.svelte';
import { DraftSyncQueue, diffPaths, type DraftFailureDisposition, type DraftTarget } from './canvasCoDrive';
import {
  acknowledgeCanvasDraftMutation, markCanvasDraftSent, releaseCanvasDraftMutation, rollbackCanvasDraftMutation,
} from './canvasReducer';
import type { ThreadStore } from './thread.svelte';
import type { WorkbenchStore } from './workbench.svelte';
import { workbenchInternals } from './workbenchInternals';

const DRAFT_SYNC_DELAY_MS = 400;
const DRAFT_SYNC_MAX_RETRIES = 4;
const DRAFT_SYNC_RETRY_BASE_MS = 1000;

function threadFor(store: WorkbenchStore, target: DraftTarget): ThreadStore | undefined {
  const thread = store[workbenchInternals].registry.threadMap.get(target.threadKey);
  return thread && thread.id === target.threadId && thread.projectId === target.projectId ? thread : undefined;
}

/** Network / 5xx / timeout / rate-limit errors are transient; other HTTP 4xx rejections are permanent. */
export function classifyDraftSyncError(error: unknown): DraftFailureDisposition {
  if (error instanceof UnauthorizedError) return 'hold';
  if (!(error instanceof HttpStatusError)) return 'retry';
  const { status } = error;
  return status >= 500 || status === 408 || status === 429 ? 'retry' : 'drop';
}

function errorDetail(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function createDraftSyncQueue(store: WorkbenchStore): DraftSyncQueue {
  return new DraftSyncQueue(
    (target, mutation) =>
      patchThreadSurfaceData(reqOptsFor(store, target.projectId), target.threadId, target.instanceId, mutation),
    {
      delayMs: DRAFT_SYNC_DELAY_MS,
      maxRetries: DRAFT_SYNC_MAX_RETRIES,
      retryBaseDelayMs: DRAFT_SYNC_RETRY_BASE_MS,
      classifyError: classifyDraftSyncError,
      onSend: (target, mutation) => {
        const thread = threadFor(store, target);
        if (thread) markCanvasDraftSent(thread, target.instanceId, mutation.clientMutationId, diffPaths(mutation));
      },
      onAck: (target, mutation) => {
        const thread = threadFor(store, target);
        if (thread) acknowledgeCanvasDraftMutation(thread, target.instanceId, mutation.clientMutationId);
      },
      onRequeue: (target, mutation, error, { willRetry }) => {
        const thread = threadFor(store, target);
        if (thread) releaseCanvasDraftMutation(thread, target.instanceId, mutation.clientMutationId);
        if (error instanceof UnauthorizedError) {
          store.authRequired = true;
          return;
        }
        if (!willRetry) {
          store.showToast(`Couldn’t sync Canvas edits (kept locally; they resend with your next edit): ${errorDetail(error)}`, 'warning');
        }
      },
      onError: (target, mutation, error) => {
        const thread = threadFor(store, target);
        if (!thread) return;
        rollbackCanvasDraftMutation(thread, target.instanceId, mutation.clientMutationId);
        void store.resyncThreadSurfaces(target.projectId, target.threadId);
        // A removed/expired tile has nothing left to sync; anything else is a visible rejection.
        if (error instanceof HttpStatusError && (error.status === 404 || error.status === 409)) return;
        store.showToast(`Canvas edit rejected and reverted: ${errorDetail(error)}`, 'warning');
      },
    },
  );
}
