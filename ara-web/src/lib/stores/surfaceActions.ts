import { workbenchInternals } from './workbenchInternals';
import { startMultiplexedStream } from './projectStream';
import { activeRequestOptions, reqOptsFor } from './connection.svelte';
import { syncThreadStatus } from './threadRegistry.svelte';
import { ensureProjectExpanded, ensureThreadInProjectSessions } from './projectSessions';
import type { WorkbenchStore } from './workbench.svelte';
import { HttpStatusError, UnauthorizedError, dispatchA2UIAction, triggerThreadSurfaceAction } from '../agui';
import { diffDataModelPaths } from './canvasCoDrive';
import { updateCanvasDraft } from './reducer';

export function updateManagedSurfaceDataModel(this: WorkbenchStore, instanceId: string, nextDataModel: Record<string, unknown>) {
  const thread = this.activeThread;
  const prevRec = thread.surfacesById[instanceId];
  const prevModel =
    prevRec && prevRec.payload.kind === 'a2ui' ? prevRec.payload.dataModel : undefined;
  updateCanvasDraft(thread, instanceId, nextDataModel);
  if (prevRec && prevRec.placement === 'canvas' && this.connected) {
    const patch = diffDataModelPaths(prevModel, nextDataModel);
    if (Object.keys(patch).length > 0) {
      this[workbenchInternals].draftSyncQueue.enqueue(thread.projectId, thread.id, instanceId, patch);
    }
  }
}

export async function confirmPendingToolAction(this: WorkbenchStore) {
  const pending = this.pendingToolConfirmation;
  this.pendingToolConfirmation = null;
  if (!pending) return;
  const thread = this.ensureThread(pending.projectId, pending.threadId);
  await this.triggerSurfaceAction(pending.instanceId, pending.actionMsg, { confirmed: true }, thread);
}

export function cancelPendingToolAction(this: WorkbenchStore) {
  this.pendingToolConfirmation = null;
}

export async function triggerSurfaceAction(this: WorkbenchStore,
  instanceId: string | null,
  actionMsg: {
    version: '1.0';
    action: {
      name: string;
      surfaceId: string;
      sourceComponentId: string;
      timestamp: string;
      context: Record<string, unknown>;
      userMessage?: string;
    };
  },
  opts?: { confirmed?: boolean },
  thread = this.activeThread,
) {
  if (!instanceId) {
    await this.triggerA2UIAction(actionMsg);
    return;
  }
  const target = this[workbenchInternals].canvasCommands.capture(thread);
  await this[workbenchInternals].draftSyncQueue.flush(instanceId);
  const { action } = actionMsg;
  const projectId = thread.projectId;
  const currentRec = thread.surfacesById[instanceId];
  const currentDataModel =
    currentRec?.payload.kind === 'a2ui' ? currentRec.payload.dataModel : undefined;
  if (target.isForeground()) startMultiplexedStream(this, projectId);
  try {
    const res = await triggerThreadSurfaceAction(target.requestOptions, thread.id, {
      instanceId,
      surfaceId: action.surfaceId,
      action,
      ...(currentDataModel ? { dataModel: currentDataModel } : {}),
      ...(opts?.confirmed ? { confirmed: true } : {}),
      model: thread.modelLabel ?? undefined,
      reasoningEffort: thread.reasoningEffort ?? undefined,
      permissionMode: thread.permissionMode ?? undefined,
    });
    if (!res.ok && res.code === 'confirmation_required' && res.confirmation) {
      if (!target.isForeground()) return;
      this.pendingToolConfirmation = {
        projectId,
        threadId: thread.id,
        instanceId,
        actionMsg,
        confirmation: res.confirmation,
      };
      return;
    }
    if (!res.ok && res.detail) {
      this.showToast(res.detail, 'error');
      return;
    }
    if (res.dataModel && typeof res.dataModel === 'object') {
      updateCanvasDraft(thread, instanceId, res.dataModel);
    }
    if (res.message) {
      this.showToast(res.message, 'info');
    }
  } catch (err) {
    if (err instanceof UnauthorizedError) {
      this.authRequired = true;
      return;
    }
    if (err instanceof HttpStatusError && err.status === 409) {
      this.showToast(err.message || 'Surface expired after reload; re-run command.', 'warning');
      return;
    }
    this.showToast(err instanceof Error ? err.message : String(err), 'error');
  }
}

export function updateA2UIDataModel(this: WorkbenchStore, surfaceId: string, nextDataModel: Record<string, unknown>) {
  const thread = this.activeThread;
  const item = thread.items.find((it) => it.kind === 'a2ui' && it.id === surfaceId);
  if (item && item.kind === 'a2ui') {
    item.surface = { ...item.surface, dataModel: nextDataModel };
  }
}

export async function triggerA2UIAction(this: WorkbenchStore, actionMsg: {
  version: '1.0';
  action: {
    name: string;
    surfaceId: string;
    sourceComponentId: string;
    timestamp: string;
    context: Record<string, unknown>;
    userMessage?: string;
  };
}) {
  const { action } = actionMsg;
  // Plugin-owned namespaced surfaces (`<plugin>:<local>`) dispatch directly (0 LLM tokens).
  if (action.surfaceId.includes(':')) {
    const thread = this.activeThread;
    try {
      for await (const ev of dispatchA2UIAction(activeRequestOptions(this), {
        version: '1.0',
        action,
        threadId: thread.id,
      })) {
        thread.applyEvent(ev, { isActive: true });
        syncThreadStatus(this, thread.projectId, thread.id, thread.status);
      }
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        return;
      }
      if (err instanceof HttpStatusError && err.status === 409) {
        this.showToast(err.message || 'Surface expired after reload; re-run command.', 'warning');
        return;
      }
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
    return;
  }

  // Model-authored surface action: NEVER route through `sendPrompt` / `handleSlashCommand`
  // (a model-controlled `userMessage` starting with `/` must not invoke local commands!).
  const projectId = this.activeProjectId;
  const thread = this.activeThread;
  if (thread.isRunning) {
    this.showToast('Wait for the current turn to finish before triggering this action.', 'warning');
    return;
  }
  const opts = reqOptsFor(this, projectId);
  ensureProjectExpanded(this, projectId);
  ensureThreadInProjectSessions(this, projectId, thread, { touchUpdatedAt: true });
  this.syncDocumentTitle();
  await this[workbenchInternals].runCommands.dispatchThreadRun(projectId, thread, opts, {
    a2uiAction: actionMsg,
  });
}
