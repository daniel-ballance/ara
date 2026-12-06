import { workbenchInternals } from './workbenchInternals';
import { startMultiplexedStream } from './projectStream';
import { activeRequestOptions, reqOptsFor } from './connection.svelte';
import { syncThreadStatus, threadKey } from './threadRegistry.svelte';
import { ensureProjectExpanded, ensureThreadInProjectSessions } from './projectSessions';
import type { WorkbenchStore } from './workbench.svelte';
import type { ThreadStore } from './thread.svelte';
import type { A2UIActionMessage } from '../a2ui';
import { HttpStatusError, UnauthorizedError, dispatchA2UIAction, triggerThreadSurfaceAction } from '../agui';
import { markCanvasDraftSubmitted, rebaseCanvasDraft, updateCanvasDraft } from './reducer';

export function updateManagedSurfaceDataModel(this: WorkbenchStore, instanceId: string, nextDataModel: Record<string, unknown>) {
  const thread = this.activeThread;
  const prevRec = thread.surfacesById[instanceId];
  const diff = updateCanvasDraft(thread, instanceId, nextDataModel);
  if (prevRec && prevRec.placement === 'canvas' && this.connected) {
    this[workbenchInternals].draftSyncQueue.enqueue(
      { threadKey: threadKey(thread.projectId, thread.id), projectId: thread.projectId, threadId: thread.id, instanceId },
      diff,
    );
  }
}

/**
 * Submit ONLY action identity + the captured server challenge token, with an empty event context and
 * payload and no data model, so core redeems the exact pinned challenge arguments instead of
 * recomputing them from (possibly mutated) local form state or stale persisted state.
 */
export async function confirmPendingToolAction(this: WorkbenchStore) {
  const confirmations = this[workbenchInternals].stage.confirmations;
  const pending = confirmations.take();
  if (!pending) return;
  const thread = this.ensureThread(pending.projectId, pending.threadId);
  const requestGen = confirmations.begin();
  const action = { ...pending.action, context: {} };
  await sendSurfaceAction(this, thread, pending.instanceId, { action }, requestGen, {
    confirmed: true,
    confirmationToken: pending.confirmation.confirmationToken,
  });
}

export function cancelPendingToolAction(this: WorkbenchStore) {
  this[workbenchInternals].stage.confirmations.clear();
}

export async function triggerSurfaceAction(this: WorkbenchStore,
  instanceId: string | null,
  actionMsg: A2UIActionMessage,
  thread = this.activeThread,
) {
  if (!instanceId) {
    await this.triggerA2UIAction(actionMsg);
    return;
  }
  const requestGen = this[workbenchInternals].stage.confirmations.begin();
  await this[workbenchInternals].draftSyncQueue.flush(threadKey(thread.projectId, thread.id), instanceId);
  const currentRec = thread.surfacesById[instanceId];
  const currentDataModel =
    currentRec?.payload.kind === 'a2ui' ? currentRec.payload.dataModel : undefined;
  // The action carries the full local data model, so every current local edit is now submitted.
  markCanvasDraftSubmitted(thread, instanceId);
  await sendSurfaceAction(this, thread, instanceId, { action: actionMsg.action, dataModel: currentDataModel }, requestGen);
}

async function sendSurfaceAction(
  store: WorkbenchStore,
  thread: ThreadStore,
  instanceId: string,
  payload: { action: A2UIActionMessage['action']; dataModel?: Record<string, unknown> },
  requestGen: number,
  confirm?: { confirmed: true; confirmationToken: string },
) {
  const target = store[workbenchInternals].canvasCommands.capture(thread);
  const { action, dataModel } = payload;
  const projectId = thread.projectId;
  if (target.isForeground()) startMultiplexedStream(store, projectId);
  try {
    const res = await triggerThreadSurfaceAction(target.requestOptions, thread.id, {
      instanceId,
      surfaceId: action.surfaceId,
      action,
      ...(dataModel ? { dataModel } : {}),
      ...(confirm ? { ...confirm, payload: {} } : {}),
      model: thread.modelLabel ?? undefined,
      reasoningEffort: thread.reasoningEffort ?? undefined,
      permissionMode: thread.permissionMode ?? undefined,
    });
    if (!res.ok && res.code === 'confirmation_required' && res.confirmation) {
      if (!target.isForeground()) return;
      store[workbenchInternals].stage.confirmations.offer(requestGen, {
        confirmation: res.confirmation,
        projectId,
        threadId: thread.id,
        instanceId,
        surfaceId: action.surfaceId,
        actionId: action.name,
        sourceComponentId: action.sourceComponentId,
        action,
      });
      return;
    }
    if (!res.ok && res.detail) {
      store.showToast(res.detail, 'error');
      return;
    }
    if (res.dataModel && typeof res.dataModel === 'object') {
      rebaseCanvasDraft(thread, instanceId, res.dataModel);
    }
    if (res.message) {
      store.showToast(res.message, 'info');
    }
  } catch (err) {
    if (err instanceof UnauthorizedError) {
      store.authRequired = true;
      return;
    }
    if (err instanceof HttpStatusError && err.status === 409) {
      store.showToast(err.message || 'Surface expired after reload; re-run command.', 'warning');
      return;
    }
    store.showToast(err instanceof Error ? err.message : String(err), 'error');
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
