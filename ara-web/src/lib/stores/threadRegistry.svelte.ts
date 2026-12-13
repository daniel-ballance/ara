import * as clientPerf from '../client-perf';
import { workbenchInternals, DEFAULT_PROJECT_ID } from './workbenchInternals';
import { loadActiveCustomizations } from './threadSettings';
import { clearHydrationRetryTimer, reqOptsFor } from './connection.svelte';
import { startMultiplexedStream } from './projectStream';
import type { HealthResponse, ProjectInfo, ThreadStatus } from '../types';
import { ThreadStore } from './thread.svelte';
import type { WorkbenchStore } from './workbench.svelte';
import { type DrawerActivity, summarizeDrawerActivity } from '../threadLifecycle';
import { defaultMakeId as makeId } from './reducer';
import { persistLastRoute } from './preferences';

export function threadKey(projectId: string, threadId: string): string {
  return projectId + ':' + threadId;
}

function createThreadStore(
  projectId: string,
  threadId: string,
  draft: string,
  health?: HealthResponse,
): ThreadStore {
  const thread = new ThreadStore(projectId, threadId);
  if (draft) thread.composerDraft = draft;
  if (health) {
    thread.modelLabel = health.model;
    thread.modelDisplayName = health.modelDisplayName ?? null;
    thread.reasoningEffort = health.reasoningEffort ?? null;
    thread.contextWindow = health.contextWindow;
    thread.permissionMode = health.permissionMode;
    thread.statusChips = health.statusChips ?? [];
  }
  return thread;
}

export class ThreadRegistryState {
  threadMap = new Map<string, ThreadStore>();
  versionCounter = $state(0);
  activeProjectId = $state<string>(DEFAULT_PROJECT_ID);
  activeThreadId = $state<string>(makeId('thread'));
  threadStatusMap = $state<Record<string, ThreadStatus>>({});
  threadRunStartedMap = $state<Record<string, string>>({});
}

export function getActiveProject(this: WorkbenchStore): ProjectInfo | null {
  return this.projects.find((p) => p.id === this.activeProjectId) ?? null;
}

export function getActiveThread(this: WorkbenchStore): ThreadStore {
  void this[workbenchInternals].registry.versionCounter;
  return this.ensureThread(this.activeProjectId, this.activeThreadId);
}

export function ensureThread(this: WorkbenchStore, projectId: string, threadId: string): ThreadStore {
  const registry = this[workbenchInternals].registry;
  const key = threadKey(projectId, threadId);
  let ts = registry.threadMap.get(key);
  if (!ts) {
    ts = createThreadStore(
      projectId, threadId, this[workbenchInternals].drafts.read(projectId, threadId), this.projectHealth[projectId],
    );
    registry.threadMap.set(key, ts);
  }
  return ts;
}

export function removeThread(store: WorkbenchStore, projectId: string, threadId: string): void {
  const key = threadKey(projectId, threadId);
  store[workbenchInternals].registry.threadMap.delete(key);
  store[workbenchInternals].drafts.clearPersistedDraft(projectId, threadId);
  const nextStatus = { ...store.threadStatusMap };
  delete nextStatus[key];
  store.threadStatusMap = nextStatus;
}

export function getRunningThreads(this: WorkbenchStore): Array<{ projectId: string; threadId: string; title: string; projectName: string }> {
  const out: Array<{ projectId: string; threadId: string; title: string; projectName: string }> = [];
  for (const [key, st] of Object.entries(this.threadStatusMap)) {
    if (st !== 'running') continue;
    const [projectId, ...rest] = key.split(':');
    const tid = rest.join(':');
    const proj = this.projects.find((p) => p.id === projectId);
    const sess = (this.projectSessions[projectId] ?? []).find((s) => s.session_id === tid);
    const ts = this[workbenchInternals].registry.threadMap.get(key);
    out.push({
      projectId,
      threadId: tid,
      title: ts?.title || sess?.title || 'Running thread',
      projectName: proj?.name || projectId,
    });
  }
  return out;
}

export function getAttentionThreads(this: WorkbenchStore): Array<{
  projectId: string;
  threadId: string;
  title: string;
  projectName: string;
  status: ThreadStatus;
}> {
  const out: Array<{
    projectId: string;
    threadId: string;
    title: string;
    projectName: string;
    status: ThreadStatus;
  }> = [];
  for (const [key, st] of Object.entries(this.threadStatusMap)) {
    if (st !== 'needs_approval' && st !== 'needs_answer') continue;
    const [projectId, ...rest] = key.split(':');
    const tid = rest.join(':');
    const proj = this.projects.find((p) => p.id === projectId);
    const sess = (this.projectSessions[projectId] ?? []).find((s) => s.session_id === tid);
    const ts = this[workbenchInternals].registry.threadMap.get(key);
    out.push({
      projectId,
      threadId: tid,
      title: ts?.title || sess?.title || 'Needs attention',
      projectName: proj?.name || projectId,
      status: st,
    });
  }
  return out;
}

export function getTotalAttentionCount(this: WorkbenchStore): number {
  return this.attentionThreads.length;
}

export function getTotalRunningCount(this: WorkbenchStore): number {
  return this.runningThreads.length;
}

export function getDrawerActivity(this: WorkbenchStore): DrawerActivity {
  return summarizeDrawerActivity({
    activeKey: threadKey(this.activeProjectId, this.activeThreadId),
    projectIds: this.sidebarProjectIds,
    projectSessions: this.projectSessions,
    threadStatusMap: this.threadStatusMap,
    nowMs: this.lifecycleNow,
  });
}

export function getThreadStatus(this: WorkbenchStore, projectId: string, threadId: string): ThreadStatus {
  return this.threadStatusMap[threadKey(projectId, threadId)] ?? 'idle';
}

export function syncThreadStatus(store: WorkbenchStore, projectId: string, threadId: string, status: ThreadStatus): void {
  const key = threadKey(projectId, threadId);
  if (store.threadStatusMap[key] !== status) {
    store.threadStatusMap = { ...store.threadStatusMap, [key]: status };
  }
  const started = store.threadRunStartedMap[key];
  if (status === 'running' && !started) {
    store.threadRunStartedMap = { ...store.threadRunStartedMap, [key]: new Date().toISOString() };
  } else if ((status === 'idle' || status === 'error') && started) {
    const { [key]: _ended, ...rest } = store.threadRunStartedMap;
    store.threadRunStartedMap = rest;
  }
  store.syncDocumentTitle();
}

export function syncDocumentTitle(this: WorkbenchStore): void {
  if (typeof document === 'undefined') return;
  const attn = this.totalAttentionCount;
  const running = this.totalRunningCount;
  const baseTitle = this.activeSessionTitle || this.workspaceName || 'Ara';
  if (attn > 0) {
    document.title = `(${attn}) ${baseTitle} · Ara`;
  } else if (running > 0) {
    document.title = `… ${baseTitle} · Ara`;
  } else {
    document.title = `${baseTitle} · Ara`;
  }
}

export function parseLocationHash(): { projectId?: string; threadId?: string } {
  if (typeof window === 'undefined') return {};
  const raw = window.location.hash.replace(/^#/, '');
  const mProj = /^\/p\/([^/]+)\/t\/([^/]+)/.exec(raw);
  if (mProj) {
    return {
      projectId: decodeURIComponent(mProj[1]),
      threadId: decodeURIComponent(mProj[2]),
    };
  }
  const mThread = /^\/t\/([^/]+)/.exec(raw);
  if (mThread) {
    return { threadId: decodeURIComponent(mThread[1]) };
  }
  return {};
}

export function pushLocationHash(store: WorkbenchStore, projectId: string, threadId: string) {
  if (typeof window === 'undefined') return;
  const target = store.hubEnabled
    ? `#/p/${encodeURIComponent(projectId)}/t/${encodeURIComponent(threadId)}`
    : `#/t/${encodeURIComponent(threadId)}`;
  if (window.location.hash !== target) {
    window.history.replaceState(null, '', target);
  }
}

export function resetToBlankThread(store: WorkbenchStore, projectId: string): string {
  const projectChanged = projectId !== store.activeProjectId;
  if (projectChanged) {
    void loadActiveCustomizations(store, projectId);
  }
  clearHydrationRetryTimer(store);
  const newId = makeId('thread');
  store[workbenchInternals].stage.onThreadSwitch(store.activeThread, projectId, newId);
  store.activeProjectId = projectId;
  store.activeThreadId = newId;
  store.stageOpen = false;
  store.stageUserCollapsed = false;
  store.stageFocusedId = null;
  store.stageMobileTab = 'chat';
  if (store.webLayout === 'canvas-first') store.toggleWebLayout();
  clientPerf.setForeground(reqOptsFor(store, projectId).baseUrl ?? '', newId);
  const ts = store.ensureThread(projectId, newId);
  ts.hydrated = true;
  persistLastRoute(projectId, newId);
  pushLocationHash(store, projectId, newId);
  if (projectChanged && store[workbenchInternals].connection.hasConnectedOnce && store.connected) {
    startMultiplexedStream(store, projectId);
  }
  store[workbenchInternals].registry.versionCounter++;
  store[workbenchInternals].stage.syncPresence();
  store.syncDocumentTitle();
  return newId;
}

export async function selectThread(this: WorkbenchStore, projectId: string, threadId: string): Promise<void> {
  const registry = this[workbenchInternals].registry;
  const projectChanged = projectId !== this.activeProjectId;
  clearHydrationRetryTimer(this);
  if (projectChanged) {
    void loadActiveCustomizations(this, projectId);
  }
  if (this.hubEnabled && (!this.projectHealth[projectId] || this.projectHealth[projectId]?.workerStatus === 'stopped')) {
    await this.connectProject(projectId, { wake: true });
  }
  // Leave the old thread's Canvas presence and drop any confirmation challenge bound to it.
  this[workbenchInternals].stage.onThreadSwitch(this.activeThread, projectId, threadId);
  this.activeProjectId = projectId;
  this.activeThreadId = threadId;
  void this.refreshWorkspaceFiles();
  persistLastRoute(projectId, threadId);
  clientPerf.setForeground(reqOptsFor(this, projectId).baseUrl ?? '', threadId);
  const thread = this.ensureThread(projectId, threadId);
  if (!thread.title) {
    const summary = (this.projectSessions[projectId] ?? []).find((s) => s.session_id === threadId);
    if (summary?.title) thread.title = summary.title;
  }
  thread.unread = false;
  this[workbenchInternals].threadTriage.onThreadSelected(projectId, threadId);
  pushLocationHash(this, projectId, threadId);
  registry.versionCounter++;

  this.stageFocusedId = null;
  this.stageUserCollapsed = false;
  this.stageMobileTab = 'chat';
  if (!thread.hydrated) {
    await this.hydrateThread(projectId, threadId);
    registry.versionCounter++;
  }
  if (projectChanged && this[workbenchInternals].connection.hasConnectedOnce && this.connected) {
    startMultiplexedStream(this, projectId);
  }
  this.stageOpen = thread.canvasTiles.length > 0;
  thread.canvasUnreadCount = 0;
  this[workbenchInternals].stage.syncPresence();
  this.syncDocumentTitle();
}

export function getThreadRunStartedAt(this: WorkbenchStore, projectId: string, threadId: string): string | null {
  return this.threadRunStartedMap[threadKey(projectId, threadId)] ?? null;
}
