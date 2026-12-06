import { lazyImport } from '../lazyImport.svelte';
import type { CanvasCommands } from './canvasCommands';
import type { DraftSyncQueue } from './canvasCoDrive';
import { updateCanvasDraft } from './reducer';
import { threadKey } from './threadRegistry.svelte';
import type { WorkbenchStore } from './workbench.svelte';
import { workbenchInternals } from './workbenchInternals';

type CanvasRuntimeModule = typeof import('./canvasRuntime');

export interface CanvasRuntime {
  module: CanvasRuntimeModule;
  commands: CanvasCommands;
  draftSyncQueue: DraftSyncQueue;
}

const runtimeModule = lazyImport(() => import('./canvasRuntime'));

/** Warm the Canvas co-driving chunk (shared by every store; later handles instantiate synchronously). */
export function preloadCanvasRuntime(): Promise<unknown> {
  return runtimeModule.load();
}

/**
 * Per-store owner of the lazily loaded Canvas co-driving runtime. Once the chunk is in memory, work
 * runs synchronously (so draft enqueue/flush timing is unchanged); before that, work queues behind
 * the single in-flight import and runs in call order.
 */
export class CanvasRuntimeHandle {
  private runtime: CanvasRuntime | null = null;
  private pending: Promise<CanvasRuntime> | null = null;

  constructor(private readonly build: (module: CanvasRuntimeModule) => Omit<CanvasRuntime, 'module'>) {}

  /** The instantiated runtime, or `null` while its chunk has not loaded (nothing can be queued then). */
  get current(): CanvasRuntime | null {
    if (!this.runtime && !this.pending && runtimeModule.current) this.instantiate(runtimeModule.current);
    return this.runtime;
  }

  /** Run `fn` against the runtime, synchronously when already loaded, else after the chunk arrives. */
  run<T>(fn: (runtime: CanvasRuntime) => T | Promise<T>): Promise<T> {
    const runtime = this.current;
    if (runtime) return Promise.resolve(fn(runtime));
    this.pending ??= runtimeModule.load().then(
      (module) => this.instantiate(module),
      (err: unknown) => {
        this.pending = null;
        throw err;
      },
    );
    return this.pending.then(fn);
  }

  /** Send every queued Canvas draft (including edits still waiting on the chunk) before a prompt. */
  async flushDrafts(): Promise<void> {
    const runtime = this.pending ? await this.pending.catch(() => null) : this.current;
    await runtime?.draftSyncQueue.flushAll();
  }

  private instantiate(module: CanvasRuntimeModule): CanvasRuntime {
    this.runtime ??= { module, ...this.build(module) };
    return this.runtime;
  }
}

/** The loaded runtime, for code that only runs inside the lazy chunk (after `run()` resolved it). */
export function loadedCanvasRuntime(store: WorkbenchStore): CanvasRuntime {
  const runtime = store[workbenchInternals].canvas.current;
  if (!runtime) throw new Error('Canvas runtime used before it loaded');
  return runtime;
}

// Synchronous surface edits stay in the entry chunk: the local draft applies on this frame, and
// only the debounced server sync waits for the runtime.

export function updateManagedSurfaceDataModel(this: WorkbenchStore, instanceId: string, nextDataModel: Record<string, unknown>) {
  const thread = this.activeThread;
  const prevRec = thread.surfacesById[instanceId];
  const diff = updateCanvasDraft(thread, instanceId, nextDataModel);
  if (prevRec && prevRec.placement === 'canvas' && this.connected) {
    const target = { threadKey: threadKey(thread.projectId, thread.id), projectId: thread.projectId, threadId: thread.id, instanceId };
    void this[workbenchInternals].canvas.run((runtime) => runtime.draftSyncQueue.enqueue(target, diff));
  }
}

export function cancelPendingToolAction(this: WorkbenchStore) {
  this[workbenchInternals].stage.confirmations.clear();
}

export function updateA2UIDataModel(this: WorkbenchStore, surfaceId: string, nextDataModel: Record<string, unknown>) {
  const thread = this.activeThread;
  const item = thread.items.find((it) => it.kind === 'a2ui' && it.id === surfaceId);
  if (item && item.kind === 'a2ui') {
    item.surface = { ...item.surface, dataModel: nextDataModel };
  }
}
