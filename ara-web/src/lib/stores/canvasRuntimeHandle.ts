import { lazyImport, type LazyImport } from '../lazyImport.svelte';
import type { A2UIActionMessage } from '../a2ui';
import type { CanvasCommands } from './canvasCommands';
import type { DataModelDiff, DraftSyncQueue, DraftTarget } from './canvasCoDrive';
import { updateCanvasDraft } from './reducer';
import type { ThreadStore } from './thread.svelte';
import { threadKey } from './threadRegistry.svelte';
import type { WorkbenchStore } from './workbench.svelte';
import { workbenchInternals } from './workbenchInternals';

type CanvasRuntimeModule = typeof import('./canvasRuntime');
export type CanvasRuntimeLoader = LazyImport<CanvasRuntimeModule>;

export interface CanvasRuntime {
  module: CanvasRuntimeModule;
  commands: CanvasCommands;
  draftSyncQueue: DraftSyncQueue;
}

interface CanvasRuntimeHandleOptions {
  /** Called once per failed chunk load that was still current (not invalidated by `reset()`). */
  onLoadError?: (error: unknown) => void;
  /** Test seam: the shared module-level loader by default. */
  loader?: CanvasRuntimeLoader | null;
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
 *
 * `reset()` (on disconnect) bumps an epoch so work queued before it never runs once the chunk lands.
 * Draft edits made before the chunk loaded are buffered here, not inside the import promise, so a
 * failed load keeps them for the next attempt (and `flushDrafts()` rejects instead of pretending).
 */
export class CanvasRuntimeHandle {
  private runtime: CanvasRuntime | null = null;
  private pending: Promise<CanvasRuntime> | null = null;
  private epoch = 0;
  private queuedDrafts: { target: DraftTarget; diff: DataModelDiff }[] = [];
  private readonly loader: CanvasRuntimeLoader;
  private readonly onLoadError: (error: unknown) => void;

  constructor(
    private readonly build: (module: CanvasRuntimeModule) => Omit<CanvasRuntime, 'module'>,
    options: CanvasRuntimeHandleOptions = {},
  ) {
    this.loader = options.loader ?? runtimeModule;
    this.onLoadError = options.onLoadError ?? (() => {});
  }

  /** The instantiated runtime, or `null` while its chunk has not loaded (nothing can be queued then). */
  get current(): CanvasRuntime | null {
    if (!this.runtime && !this.pending && this.loader.current) this.instantiate(this.loader.current);
    return this.runtime;
  }

  /** Draft edits still waiting on the chunk (retained across a failed load). */
  get queuedDraftCount(): number {
    return this.queuedDrafts.length;
  }

  /**
   * Run `fn` against the runtime, synchronously when already loaded, else after the chunk arrives.
   * Resolves `undefined` (after reporting via `onLoadError`) when the chunk fails to load, and when a
   * `reset()` happened while it was loading: queued work never runs against a disconnected store.
   */
  run<T>(fn: (runtime: CanvasRuntime) => T | Promise<T>): Promise<T | undefined> {
    const runtime = this.current;
    if (runtime) return Promise.resolve(fn(runtime));
    const epoch = this.epoch;
    return this.load().then(
      (loaded) => (epoch === this.epoch ? fn(loaded) : undefined),
      () => undefined,
    );
  }

  /** Queue a debounced draft sync; before the chunk loads the edit is buffered outside the import. */
  enqueueDraft(target: DraftTarget, diff: DataModelDiff): void {
    const runtime = this.current;
    if (runtime) {
      runtime.draftSyncQueue.enqueue(target, diff);
      return;
    }
    this.queuedDrafts.push({ target, diff });
    this.load().catch(() => {});
  }

  /**
   * Send every queued Canvas draft (including edits still waiting on the chunk) before a prompt.
   * Rejects when buffered edits cannot be sent because the chunk failed to load.
   */
  async flushDrafts(): Promise<void> {
    const runtime = this.pending || this.queuedDrafts.length > 0 ? await this.load() : this.current;
    await runtime?.draftSyncQueue.flushAll();
  }

  /** Invalidate queued pre-load work and drop unsent drafts and timers (called on disconnect). */
  reset(): void {
    this.epoch++;
    this.queuedDrafts = [];
    this.runtime?.draftSyncQueue.clear();
  }

  private load(): Promise<CanvasRuntime> {
    if (this.runtime) return Promise.resolve(this.runtime);
    const epoch = this.epoch;
    this.pending ??= this.loader.load().then(
      (module) => this.instantiate(module),
      (err: unknown) => {
        this.pending = null;
        if (epoch === this.epoch) this.onLoadError(err);
        throw err;
      },
    );
    return this.pending;
  }

  private instantiate(module: CanvasRuntimeModule): CanvasRuntime {
    if (!this.runtime) {
      this.runtime = { module, ...this.build(module) };
      const drafts = this.queuedDrafts;
      this.queuedDrafts = [];
      for (const { target, diff } of drafts) this.runtime.draftSyncQueue.enqueue(target, diff);
    }
    return this.runtime;
  }
}

/** The loaded runtime, for code that only runs inside the lazy chunk (after `run()` resolved it). */
export function loadedCanvasRuntime(store: WorkbenchStore): CanvasRuntime {
  const runtime = store[workbenchInternals].canvas.current;
  if (!runtime) throw new Error('Canvas runtime used before it loaded');
  return runtime;
}

/**
 * Run a Canvas command pinned to the thread that was active when the user acted, so a command
 * issued on Thread A while the chunk loads never lands on Thread B after a switch.
 */
export function runCanvasCommand<T>(store: WorkbenchStore, fn: (commands: CanvasCommands) => T | Promise<T>) {
  const thread = store.activeThread;
  return store[workbenchInternals].canvas.run((runtime) => fn(runtime.commands.forThread(thread)));
}

/** Surface action entry point: captures the originating thread synchronously (see `runCanvasCommand`). */
export function runSurfaceAction(store: WorkbenchStore, instanceId: string | null, actionMsg: A2UIActionMessage, thread: ThreadStore = store.activeThread) {
  return store[workbenchInternals].canvas.run((runtime) => runtime.module.triggerSurfaceAction.call(store, instanceId, actionMsg, thread));
}

// Synchronous surface edits stay in the entry chunk: the local draft applies on this frame, and
// only the debounced server sync waits for the runtime.

export function updateManagedSurfaceDataModel(this: WorkbenchStore, instanceId: string, nextDataModel: Record<string, unknown>) {
  const thread = this.activeThread;
  const prevRec = thread.surfacesById[instanceId];
  const diff = updateCanvasDraft(thread, instanceId, nextDataModel);
  if (prevRec && prevRec.placement === 'canvas' && this.connected) {
    const target = { threadKey: threadKey(thread.projectId, thread.id), projectId: thread.projectId, threadId: thread.id, instanceId };
    this[workbenchInternals].canvas.enqueueDraft(target, diff);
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
