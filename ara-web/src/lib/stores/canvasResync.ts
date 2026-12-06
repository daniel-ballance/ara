import { fetchThreadSurfaces, type AGUIRequestOptions } from '../agui';
import { threadKey } from './threadRegistry.svelte';
import type { ThreadStore } from './thread.svelte';

interface CanvasResyncPort {
  requestOptions(projectId: string): AGUIRequestOptions;
  getThread(projectId: string, threadId: string): ThreadStore | undefined;
  ensureThread(projectId: string, threadId: string): ThreadStore;
}

/**
 * Re-fetches a thread's authoritative Canvas projection (`GET /threads/{id}/surfaces`) after a
 * revision gap, conflict, or cold attach. Stays in the entry chunk (boot hydrates the server's
 * default thread with it) while the rest of Canvas co-driving loads lazily (`canvasRuntime.ts`).
 * Concurrent calls per thread share one in-flight fetch.
 */
export class CanvasResync {
  private readonly inflight = new Map<string, Promise<void>>();

  constructor(private readonly port: CanvasResyncPort) {}

  async resyncThreadSurfaces(projectId: string, threadId: string): Promise<void> {
    const key = threadKey(projectId, threadId);
    const inflight = this.inflight.get(key);
    if (inflight) return inflight;
    const thread = this.port.ensureThread(projectId, threadId);
    const resync = (async () => {
      try {
        for (let attempt = 0; attempt < 2; attempt += 1) {
          const proj = await fetchThreadSurfaces(this.port.requestOptions(projectId), threadId);
          if (this.port.getThread(projectId, threadId) !== thread) return;
          if (proj.canvasRev >= thread.canvasRev) {
            thread.applySurfacesProjection(proj);
            return;
          }
        }
      } catch {
        // Keep the gap pending so the next commit retries the fetch.
      }
    })();
    this.inflight.set(key, resync);
    try {
      await resync;
    } finally {
      this.inflight.delete(key);
    }
  }
}
