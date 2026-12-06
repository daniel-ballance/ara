import {
  HttpStatusError, UnauthorizedError, type AGUIRequestOptions,
  applyThreadCanvasTemplate, arrangeThreadSurfaces, createThreadCanvasPage, deleteCanvasTemplate, dismissThreadSurface,
  fetchCanvasTemplates, fetchThreadSurfaces, moveThreadSurfaceToPage, promoteThreadSurface, removeThreadCanvasPage,
  renameThreadCanvasPage, reorderThreadCanvasPages, resetThreadSurfacesLayout, restoreThreadSurface, saveThreadCanvasTemplate,
} from '../agui';
import { CANVAS_COMMIT_EVENT_NAME } from '../protocol';
import type { CanvasCommitValue, CanvasTemplateSummary, SaveCanvasTemplateInput, TileSize } from '../types';
import { threadKey } from './threadRegistry.svelte';
import type { ThreadStore } from './thread.svelte';

interface CanvasMutationTarget {
  thread: ThreadStore;
  requestOptions: AGUIRequestOptions;
  isForeground: () => boolean;
  onCommit: (commit: CanvasCommitValue, status: 'applied' | 'duplicate' | 'gap') => void;
  onConflict: () => Promise<void>;
  onError: (error: unknown) => void;
  onUnauthorized: () => void;
}

interface CanvasMutationOptions<Result> {
  afterCommit?: (result: Result, isForeground: boolean) => void;
  resyncOnConflict?: boolean;
  handleUnauthorized?: boolean;
  handleCommit?: boolean;
}

async function runCanvasMutation<Result extends { commit?: CanvasCommitValue | null }>(
  target: CanvasMutationTarget,
  operation: (options: AGUIRequestOptions, thread: ThreadStore) => Promise<Result>,
  {
    afterCommit,
    resyncOnConflict = false,
    handleUnauthorized = true,
    handleCommit = true,
  }: CanvasMutationOptions<Result> = {},
): Promise<void> {
  try {
    const result = await operation(target.requestOptions, target.thread);
    if (result.commit) {
      target.thread.applyEvent(
        { type: 'CUSTOM', name: CANVAS_COMMIT_EVENT_NAME, value: result.commit },
        { isActive: target.isForeground(), onCanvasCommit: handleCommit ? target.onCommit : undefined },
      );
    }
    afterCommit?.(result, target.isForeground());
  } catch (error) {
    if (handleUnauthorized && error instanceof UnauthorizedError) {
      target.onUnauthorized();
      return;
    }
    if (resyncOnConflict && error instanceof HttpStatusError && error.status === 409) {
      await target.onConflict();
    }
    target.onError(error);
  }
}

export interface CanvasTemplateOptions {
  data?: Record<string, unknown> | null;
  mode?: 'replace' | 'append' | 'new_page' | null;
  tileIds?: string[] | null;
  pageId?: string | null;
  pageTitle?: string | null;
  onlyIfPristine?: boolean;
}

export interface DismissedSurface {
  projectId: string;
  threadId: string;
  instanceId: string;
  title: string;
  undoToken: string;
}

export interface CanvasTemplatesState {
  byProject: Record<string, CanvasTemplateSummary[]>;
  loading: boolean;
}

interface CanvasCommandsPort {
  activeThread(): ThreadStore;
  activeProjectId(): string;
  requestOptions(projectId: string): AGUIRequestOptions;
  isForeground(thread: ThreadStore): boolean;
  getThread(projectId: string, threadId: string): ThreadStore | undefined;
  ensureThread(projectId: string, threadId: string): ThreadStore;
  onCommit(projectId: string, threadId: string, commit: CanvasCommitValue, status: 'applied' | 'duplicate' | 'gap'): void;
  showToast(message: string, tone: 'info' | 'warning' | 'error'): void;
  requireAuth(): void;
  selectCanvasPage(pageId: string): void;
  openStage(instanceId?: string | null): void;
  offerUndo(surface: DismissedSurface): void;
  getUndo(): DismissedSurface | null;
  dismissUndo(): void;
  announce(text: string): void;
}

export class CanvasCommands {
  constructor(
    private readonly templates: CanvasTemplatesState,
    private readonly port: CanvasCommandsPort,
  ) {}

  private canvasResyncs = new Map<string, Promise<void>>();

  async resyncThreadSurfaces(projectId: string, threadId: string) {
    const key = threadKey(projectId, threadId);
    const inflight = this.canvasResyncs.get(key);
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
    this.canvasResyncs.set(key, resync);
    try {
      await resync;
    } finally {
      this.canvasResyncs.delete(key);
    }
  }

  capture(thread = this.port.activeThread(), undo = false) {
    const { projectId, id: threadId } = thread;
    return {
      thread,
      requestOptions: this.port.requestOptions(projectId),
      isForeground: () => this.port.isForeground(thread),
      onCommit: (commit: CanvasCommitValue, status: 'applied' | 'duplicate' | 'gap') =>
        this.port.getThread(projectId, threadId) === thread && this.port.onCommit(projectId, threadId, commit, status),
      onConflict: () => this.resyncThreadSurfaces(projectId, threadId),
      onError: (error: unknown) => this.port.showToast(
        error instanceof Error ? error.message : undo ? 'Undo window expired.' : String(error),
        undo ? 'warning' : 'error',
      ),
      onUnauthorized: () => { this.port.requireAuth(); },
    };
  }

  async createCanvasPage(title: string, afterPageId?: string) {
    const trimmed = title.trim();
    if (!trimmed) return;
    await runCanvasMutation(
      this.capture(),
      (opts, thread) => createThreadCanvasPage(opts, thread.id, { title: trimmed, afterPageId }),
      { afterCommit: ({ page }, foreground) => {
        if (!foreground) return;
        this.port.selectCanvasPage(page.id);
        this.port.openStage();
      } },
    );
  }

  async renameCanvasPage(pageId: string, title: string) {
    const trimmed = title.trim();
    if (!trimmed) return;
    await runCanvasMutation(this.capture(),
      (opts, thread) => renameThreadCanvasPage(opts, thread.id, pageId, trimmed));
  }

  async reorderCanvasPages(pageOrder: string[]) {
    await runCanvasMutation(this.capture(),
      (opts, thread) => reorderThreadCanvasPages(opts, thread.id, {
        pageOrder,
        expectedLayoutRev: thread.canvasLayout.layoutRev,
      }),
      { resyncOnConflict: true });
  }

  async removeCanvasPage(pageId: string, moveTilesTo?: string) {
    await runCanvasMutation(this.capture(),
      (opts, thread) => removeThreadCanvasPage(opts, thread.id, pageId, moveTilesTo));
  }

  async moveCanvasTileToPage(instanceId: string, targetPageId: string, targetPageTitle?: string) {
    const target = this.capture();
    await runCanvasMutation(target,
      (opts, thread) => moveThreadSurfaceToPage(opts, thread.id, instanceId, { targetPageId, targetPageTitle }),
      { afterCommit: ({ pageId }) => {
        const page = target.thread.canvasPages.find((p) => p.id === pageId);
        this.port.showToast('Moved tile to “' + (page?.title ?? pageId) + '”.', 'info');
      } });
  }

  async promoteSurface(instanceId: string, size?: TileSize) {
    await runCanvasMutation(this.capture(),
      (opts, thread) => promoteThreadSurface(opts, thread.id, instanceId, {
        ...(size ? { size } : {}),
        pageId: thread.resolvedActiveCanvasPageId,
      }),
      {
        resyncOnConflict: true,
        afterCommit: (_result, foreground) => { if (foreground) this.port.openStage(instanceId); },
      });
  }

  async arrangeCanvas(order?: string[], sizes?: Record<string, TileSize>, pageId?: string) {
    await runCanvasMutation(this.capture(),
      (opts, thread) => arrangeThreadSurfaces(opts, thread.id, {
        expectedLayoutRev: thread.canvasLayout.layoutRev, order, sizes, pageId,
      }),
      { resyncOnConflict: true });
  }

  async resetCanvasLayout() {
    await runCanvasMutation(this.capture(),
      (opts, thread) => resetThreadSurfacesLayout(opts, thread.id),
      {
        handleUnauthorized: false,
        handleCommit: false,
        afterCommit: () => this.port.showToast('Canvas arrangement handed back to agent.', 'info'),
      });
  }

  async refreshCanvasTemplates(projectId = this.port.activeProjectId()) {
    this.templates.loading = true;
    try {
      const data = await fetchCanvasTemplates(this.port.requestOptions(projectId));
      this.templates.byProject = {
        ...this.templates.byProject,
        [projectId]: data.templates,
      };
    } catch (err) {
      if (err instanceof UnauthorizedError) this.port.requireAuth();
    } finally {
      this.templates.loading = false;
    }
  }

  async applyCanvasTemplate(
    name: string,
    opts?: CanvasTemplateOptions,
  ) {
    const target = this.capture();
    await runCanvasMutation(target,
      (requestOptions, thread) => applyThreadCanvasTemplate(requestOptions, thread.id, { name, ...opts }),
      { afterCommit: (result, foreground) => {
        // `skipped: not_pristine` means the thread already has server tiles: hydrate them now.
        if (result.skipped) {
          void this.resyncThreadSurfaces(target.thread.projectId, target.thread.id);
          return;
        }
        if (foreground) this.port.openStage();
        this.port.showToast(
          `Opened Canvas template “${result.templateName}” (${result.tileCount} tile${result.tileCount === 1 ? '' : 's'}).`,
          'info',
        );
      } });
  }

  async saveCanvasTemplate(input: SaveCanvasTemplateInput): Promise<boolean> {
    const thread = this.port.activeThread();
    try {
      const res = await saveThreadCanvasTemplate(this.port.requestOptions(thread.projectId), thread.id, input);
      await this.refreshCanvasTemplates(thread.projectId);
      const skipped =
        res.skippedExtensionTiles.length > 0
          ? ` (skipped ${res.skippedExtensionTiles.length} plugin tile${res.skippedExtensionTiles.length === 1 ? '' : 's'})`
          : '';
      this.port.showToast(
        `Saved template “${res.name}” (${res.tileCount} tile${res.tileCount === 1 ? '' : 's'}) to ${res.scope}${skipped}.`,
        'info',
      );
      return true;
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.port.requireAuth();
        return false;
      }
      throw err;
    }
  }

  async deleteSavedCanvasTemplate(name: string, scope: 'workspace' | 'user') {
    const projectId = this.port.activeProjectId();
    try {
      await deleteCanvasTemplate(this.port.requestOptions(projectId), name, scope);
      await this.refreshCanvasTemplates(projectId);
      this.port.showToast(`Deleted Canvas template “${name}”.`, 'info');
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.port.requireAuth();
        return;
      }
      this.port.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  }

  async dismissSurface(instanceId: string) {
    const thread = this.port.activeThread();
    const rec = thread.surfacesById[instanceId];
    const title = rec?.payload.title || rec?.surfaceId || 'Tile';
    await runCanvasMutation(this.capture(thread),
      (opts, target) => dismissThreadSurface(opts, target.id, instanceId),
      { afterCommit: (res) => {
        if (res.undoToken) {
          this.port.offerUndo({
            projectId: thread.projectId,
            threadId: thread.id,
            instanceId,
            title,
            undoToken: res.undoToken,
          });
          this.port.announce(`Dismissed “${title}”. Actions available`);
        }
      } });
  }

  async restoreDismissedSurface() {
    const pending = this.port.getUndo();
    if (!pending) return;
    this.port.dismissUndo();
    const thread = this.port.ensureThread(pending.projectId, pending.threadId);
    await runCanvasMutation(this.capture(thread, true),
      (opts, target) => restoreThreadSurface(opts, target.id, pending.instanceId, pending.undoToken),
      { handleUnauthorized: false });
  }
}
