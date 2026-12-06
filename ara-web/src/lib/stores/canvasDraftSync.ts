/**
 * Wires the per-surface `DraftSyncQueue` to the HTTP API and to each thread's dirty-path bookkeeping:
 * batches are tagged on send, acknowledged per `clientMutationId`, and failures are surfaced (never
 * silently dropped) while their paths stay locally dirty.
 */
import { HttpStatusError, UnauthorizedError, patchThreadSurfaceData } from '../agui';
import { reqOptsFor } from './connection.svelte';
import { DraftSyncQueue, diffPaths, type DraftTarget } from './canvasCoDrive';
import { acknowledgeCanvasDraftMutation, markCanvasDraftSent, releaseCanvasDraftMutation } from './canvasReducer';
import type { ThreadStore } from './thread.svelte';
import type { WorkbenchStore } from './workbench.svelte';
import { workbenchInternals } from './workbenchInternals';

const DRAFT_SYNC_DELAY_MS = 400;

function threadFor(store: WorkbenchStore, target: DraftTarget): ThreadStore | undefined {
  const thread = store[workbenchInternals].registry.threadMap.get(target.threadKey);
  return thread && thread.id === target.threadId && thread.projectId === target.projectId ? thread : undefined;
}

export function createDraftSyncQueue(store: WorkbenchStore): DraftSyncQueue {
  return new DraftSyncQueue(
    (target, mutation) =>
      patchThreadSurfaceData(reqOptsFor(store, target.projectId), target.threadId, target.instanceId, mutation),
    {
      delayMs: DRAFT_SYNC_DELAY_MS,
      onSend: (target, mutation) => {
        const thread = threadFor(store, target);
        if (thread) markCanvasDraftSent(thread, target.instanceId, mutation.clientMutationId, diffPaths(mutation));
      },
      onAck: (target, mutation) => {
        const thread = threadFor(store, target);
        if (thread) acknowledgeCanvasDraftMutation(thread, target.instanceId, mutation.clientMutationId);
      },
      onError: (target, mutation, error) => {
        const thread = threadFor(store, target);
        if (thread) releaseCanvasDraftMutation(thread, target.instanceId, mutation.clientMutationId);
        if (error instanceof UnauthorizedError) {
          store.authRequired = true;
          return;
        }
        // A removed/expired tile has nothing left to sync; anything else is a real (visible) failure.
        if (error instanceof HttpStatusError && (error.status === 404 || error.status === 409)) return;
        const detail = error instanceof Error ? error.message : String(error);
        store.showToast(`Couldn’t sync Canvas edits (kept locally): ${detail}`, 'warning');
      },
    },
  );
}
