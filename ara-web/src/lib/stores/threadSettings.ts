import { reqOptsFor } from './connection.svelte';
import { workbenchInternals } from './workbenchInternals';
import { syncWebCapabilities } from '../uiCapabilities';
import type { WorkbenchStore } from './workbench.svelte';
import {
  UnauthorizedError,
  compactThread,
  createThreadWorktree,
  exportThreadBlob,
  fetchModels,
  setPermissionMode,
  setReasoningEffort,
  switchModel,
} from '../agui';
import { REASONING_EFFORT_OPTIONS, formatEffortLabel, formatPermissionMode, formatPrettyModel } from '../format';
import type { PermissionMode, ReasoningEffort } from '../types';
import { defaultMakeId as makeId } from './reducer';

const UI_EFFORT_CYCLE: ReadonlyArray<ReasoningEffort | null> = REASONING_EFFORT_OPTIONS.map(o => o.value);

export async function compactActiveThread(this: WorkbenchStore, focus?: string | null) {
  const projectId = this.activeProjectId;
  const thread = this.activeThread;
  if (thread.isRunning) {
    this.showToast('Cannot compact while a turn is running', 'warning');
    return;
  }
  try {
    const data = await compactThread(reqOptsFor(this, projectId), thread.id, focus);
    await this.hydrateThread(projectId, thread.id);
    this[workbenchInternals].registry.versionCounter++;
    const r = data.result;
    const noticeText = r.compacted
      ? `Compacted ${r.before_messages} → ${r.after_messages} msgs (~${r.before_tokens} → ~${r.after_tokens} tok)`
      : 'History already compact';
    thread.items.push({
      kind: 'notice',
      id: makeId('notice'),
      text: noticeText,
      level: 'info',
      category: 'system',
    });
    this.announce(noticeText);
  } catch (err) {
    this.showToast(err instanceof Error ? err.message : String(err), 'error');
  }
}

export async function exportActiveThread(this: WorkbenchStore, format: 'html' | 'jsonl' = 'html') {
  const projectId = this.activeProjectId;
  const thread = this.activeThread;
  try {
    const { blob, filename } = await exportThreadBlob(
      reqOptsFor(this, projectId),
      thread.id,
      format,
    );
    if (typeof document !== 'undefined') {
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    }
    this.showToast(`Exported ${filename}`, 'info');
  } catch (err) {
    this.showToast(err instanceof Error ? err.message : String(err), 'error');
  }
}

export async function isolateActiveThreadWorktree(this: WorkbenchStore, branch?: string | null) {
  const projectId = this.activeProjectId;
  const thread = this.activeThread;
  if (this.projectMode === 'chat') {
    this.showToast('Git worktrees are only supported in code projects', 'warning');
    return;
  }
  try {
    const info = await createThreadWorktree(reqOptsFor(this, projectId), thread.id, branch);
    thread.worktreePath = info.worktree_path;
    thread.branch = info.branch;
    this[workbenchInternals].registry.versionCounter++;
    await this.refreshSessionsForProject(projectId);
    this.announce(`Isolated thread in worktree (${info.branch})`);
  } catch (err) {
    this.showToast(err instanceof Error ? err.message : String(err), 'error');
  }
}

export async function refreshModels(this: WorkbenchStore, projectId = this.activeProjectId) {
  this.modelsLoading = true;
  this.modelsError = null;
  try {
    if (this.hubEnabled && this.projectHealth[projectId]?.workerStatus === 'stopped') {
      if (!await this.connectProject(projectId, { wake: true })) return;
    }
    const data = await fetchModels(reqOptsFor(this, projectId));
    this.projectModels = { ...this.projectModels, [projectId]: data.models };
    const health = this.projectHealth[projectId];
    if (health && data.active) {
      this.projectHealth = {
        ...this.projectHealth,
        [projectId]: {
          ...health,
          model: data.active,
          modelDisplayName: data.activeDisplayName ?? null,
        },
      };
    }
  } catch (err) {
    if (err instanceof UnauthorizedError) this.authRequired = true;
    else this.modelsError = 'Could not load available models.';
  } finally {
    this.modelsLoading = false;
  }
}

export async function selectModel(this: WorkbenchStore, modelRef: string): Promise<boolean> {
  if (this.isRunning) {
    this.showToast('Wait for this turn to finish before changing settings.', 'warning');
    return false;
  }
  const projectId = this.activeProjectId;
  const thread = this.activeThread;
  try {
    const data = await switchModel(reqOptsFor(this, projectId), modelRef);
    thread.modelLabel = data.model;
    thread.modelDisplayName = data.modelDisplayName ?? null;
    if (data.reasoningEffort !== undefined) thread.reasoningEffort = data.reasoningEffort ?? null;
    thread.contextWindow = data.contextWindow;
    const health = this.projectHealth[projectId];
    if (health) {
      this.projectHealth = {
        ...this.projectHealth,
        [projectId]: {
          ...health,
          model: data.model,
          modelDisplayName: data.modelDisplayName ?? null,
          reasoningEffort: data.reasoningEffort === undefined ? health.reasoningEffort : data.reasoningEffort,
          contextWindow: data.contextWindow,
        },
      };
    }
    this[workbenchInternals].registry.versionCounter++;
    this.announce(`Switched model to ${formatPrettyModel(data.model, data.modelDisplayName)}`);
    return true;
  } catch (err) {
    if (err instanceof UnauthorizedError) {
      this.authRequired = true;
      return false;
    }
    this.showToast(err instanceof Error ? err.message : String(err), 'error');
    return false;
  }
}

export async function selectReasoningEffort(this: WorkbenchStore, effort: ReasoningEffort | null): Promise<boolean> {
  if (this.isRunning) {
    this.showToast('Wait for this turn to finish before changing settings.', 'warning');
    return false;
  }
  const projectId = this.activeProjectId;
  const thread = this.activeThread;
  try {
    const data = await setReasoningEffort(reqOptsFor(this, projectId), effort);
    thread.reasoningEffort = data.reasoningEffort;
    const health = this.projectHealth[projectId];
    if (health) {
      this.projectHealth = {
        ...this.projectHealth,
        [projectId]: { ...health, reasoningEffort: data.reasoningEffort },
      };
    }
    this[workbenchInternals].registry.versionCounter++;
    this.announce(`Reasoning effort: ${formatEffortLabel(data.reasoningEffort)}`);
    return true;
  } catch (err) {
    if (err instanceof UnauthorizedError) {
      this.authRequired = true;
      return false;
    }
    this.showToast(err instanceof Error ? err.message : String(err), 'error');
    return false;
  }
}

export async function cycleReasoningEffort(this: WorkbenchStore) {
  const current = this.reasoningEffort;
  const idx = UI_EFFORT_CYCLE.indexOf(current);
  const next = UI_EFFORT_CYCLE[(idx + 1) % UI_EFFORT_CYCLE.length];
  await this.selectReasoningEffort(next);
}

export async function selectPermissionMode(this: WorkbenchStore, mode: PermissionMode): Promise<boolean> {
  if (this.isRunning) {
    this.showToast('Wait for this turn to finish before changing settings.', 'warning');
    return false;
  }
  const projectId = this.activeProjectId;
  const thread = this.activeThread;
  try {
    const data = await setPermissionMode(reqOptsFor(this, projectId), mode);
    thread.permissionMode = data.permissionMode;
    const health = this.projectHealth[projectId];
    if (health) {
      this.projectHealth = {
        ...this.projectHealth,
        [projectId]: { ...health, permissionMode: data.permissionMode },
      };
    }
    this[workbenchInternals].registry.versionCounter++;
    this.announce(`Permissions: ${formatPermissionMode(data.permissionMode)}`);
    return true;
  } catch (err) {
    if (err instanceof UnauthorizedError) {
      this.authRequired = true;
      return false;
    }
    this.showToast(err instanceof Error ? err.message : String(err), 'error');
    return false;
  }
}

export async function loadActiveCustomizations(store: WorkbenchStore, projectId: string, force = false): Promise<void> {
  const opts = reqOptsFor(store, projectId);
  try {
    await store.customizations.loadForProject(projectId, opts, { force });
    await syncWebCapabilities(opts, store[workbenchInternals].stage.presence.clientId, store.customizations, { force });
  } catch (err) {
    if (err instanceof UnauthorizedError) {
      store.authRequired = true;
    }
  }
}

export function syncActiveWebCapabilities(store: WorkbenchStore, force = false): void {
  const projectId = store.customizations.currentProjectId ?? store.activeProjectId;
  if (!projectId) return;
  void syncWebCapabilities(
    reqOptsFor(store, projectId),
    store[workbenchInternals].stage.presence.clientId,
    store.customizations,
    { force },
  ).catch((err) => {
    if (err instanceof UnauthorizedError) store.authRequired = true;
  });
}
