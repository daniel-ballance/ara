import {
  getProjectInternal,
  resyncAfterReconnect,
  reqOptsFor,
  fetchWithTimeout,
  scheduleBackgroundStatusPoll,
  handleOffline,
} from './connection.svelte';
import { resetProjectJournal, handleProjectEvent, followProjectJournal } from './projectJournal';
import { workbenchInternals } from './workbenchInternals';
import type { WorkbenchStore } from './workbench.svelte';
import { isBrowserOffline, isPageVisible } from './browserLifecycle';
import { UnauthorizedError, fetchHealth, wakeProject } from '../agui';
import { parseWebLayoutOverrides } from './canvasLayoutOverrides';
import type { HealthResponse } from '../types';
import { threadKey } from './threadRegistry.svelte';

export function applyProjectHealth(store: WorkbenchStore,
  projectId: string,
  health: HealthResponse,
  opts?: { preserveSeq?: boolean; rehydrateOnRestart?: boolean },
) {
  store.projectHealth = { ...store.projectHealth, [projectId]: health };
  const st = getProjectInternal(store, projectId);
  const restarted = Boolean(health.runtimeId && st.runtimeId && health.runtimeId !== st.runtimeId);
  if (health.runtimeId) st.runtimeId = health.runtimeId;
  if (restarted) resetProjectJournal(store, projectId);
  st.health = health;
  if (restarted && projectId === store.activeProjectId && opts?.rehydrateOnRestart !== false) {
    void resyncAfterReconnect(store, projectId);
  }
  st.connected = true;
  if (!opts?.preserveSeq && typeof health.lastSeq === 'number' && health.lastSeq > st.lastSeq) {
    st.lastSeq = health.lastSeq;
  }
  if (health.threadStatuses) {
    const next = { ...store.threadStatusMap };
    for (const [tid, status] of Object.entries(health.threadStatuses)) {
      next[threadKey(projectId, tid)] = status;
    }
    store.threadStatusMap = next;
  }
  if (health.threadRunStartedAt) {
    const prefix = threadKey(projectId, '');
    const next = Object.fromEntries(
      Object.entries(store.threadRunStartedMap).filter(([key]) => !key.startsWith(prefix)),
    );
    for (const [tid, at] of Object.entries(health.threadRunStartedAt)) next[prefix + tid] = at;
    store.threadRunStartedMap = next;
  }
  if (projectId === store.activeProjectId && !store[workbenchInternals].stage.webLayoutUserSet) {
    const overrides = parseWebLayoutOverrides();
    if (overrides.layout) {
      store.webLayout = overrides.layout;
    } else if (health.webLayout === 'canvas-first' || health.webLayout === 'chat-first') {
      store.webLayout = health.webLayout;
    }
    if (overrides.canvas) {
      store.defaultCanvasTemplate = overrides.canvas;
    } else if (health.defaultCanvas !== undefined) {
      store.defaultCanvasTemplate = health.defaultCanvas;
    }
    if (typeof health.followAgent === 'boolean') {
      store.followAgent = health.followAgent;
    }
    if (health.copilotDock === 'collapsed') {
      store.copilotOpen = false;
    }
  }
}

export async function connectProject(this: WorkbenchStore, projectId: string, { wake = false } = {}): Promise<boolean> {
  if (wake && this.hubEnabled && projectId !== this.primaryProjectId) {
    try {
      await wakeProject(reqOptsFor(this, projectId), projectId);
    } catch (err) {
      if (err instanceof UnauthorizedError) this.authRequired = true;
      else this.showToast(err instanceof Error ? err.message : String(err), 'error');
      return false;
    }
  }
  const st = getProjectInternal(this, projectId);
  if (st.loading) return st.connected;
  st.loading = true;
  try {
    const health = await fetchWithTimeout(this, (signal) =>
      fetchHealth(reqOptsFor(this, projectId), signal),
    );
    applyProjectHealth(this, projectId, health);
    await this.refreshSessionsForProject(projectId);
    if (health.workerStatus !== 'stopped' && projectId === this.activeProjectId) {
      void this.refreshWorkspaceFiles(undefined, projectId);
      void this.refreshContext();
    }
    // Only hold a long-lived SSE stream for the active project so a tab uses at most one connection.
    if (projectId === this.activeProjectId && this[workbenchInternals].connection.hasConnectedOnce) {
      startMultiplexedStream(this, projectId);
    }
    scheduleBackgroundStatusPoll(this);
    return true;
  } catch (err) {
    if (err instanceof UnauthorizedError) {
      this.authRequired = true;
    } else {
      this.showToast(
        `Could not connect to project: ${err instanceof Error ? err.message : String(err)}`,
        'error',
      );
    }
    return false;
  } finally {
    st.loading = false;
  }
}

export function startMultiplexedStream(store: WorkbenchStore, projectId: string) {
  if (store[workbenchInternals].connection.pausedForBackground || !isPageVisible()) return;
  if (isBrowserOffline()) {
    handleOffline(store);
    return;
  }
  // Enforce a single long-lived SSE connection per tab: close any other project's stream first.
  for (const [pid, other] of store[workbenchInternals].connection.projectInternal) {
    if (pid !== projectId && other.streamAbort) {
      other.streamAbort.abort();
      other.streamAbort = null;
    }
  }
  const st = getProjectInternal(store, projectId);
  if (st.streamAbort) return;

  const controller = new AbortController();
  st.streamAbort = controller;

  void followProjectJournal({
    signal: controller.signal,
    cursor: st,
    requestOptions: () => reqOptsFor(store, projectId),
    initialBackoffMs: store[workbenchInternals].connection.initialBackoffMs,
    openTimeoutMs: store[workbenchInternals].connection.streamOpenTimeoutMs,
    stallTimeoutMs: store[workbenchInternals].connection.streamStallTimeoutMs,
    canConnect: () => !store[workbenchInternals].connection.pausedForBackground && isPageVisible() && !isBrowserOffline(),
    onOpen: (hadDropped) => {
      st.connected = true;
      if (projectId !== store.activeProjectId) return;
      store.connected = true;
      store.connectionStatus = 'connected';
      store.connectionError = null;
      if (hadDropped) void resyncAfterReconnect(store, projectId, { probe: true });
    },
    onEvent: (event) => handleProjectEvent(store, projectId, event),
    onDrop: (timedOutOpening) => {
      st.connected = false;
      if (projectId !== store.activeProjectId) return;
      const offline = isBrowserOffline();
      store.connected = false;
      store.connectionStatus = offline ? 'offline' : 'reconnecting';
      store.connectionError = offline
        ? 'Offline — waiting for network connection.'
        : timedOutOpening
          ? 'Live connection unavailable (too many open tabs or server unreachable) — retrying…'
          : 'Connection lost — reconnecting…';
    },
    onUnauthorized: () => {
      store.authRequired = true;
      store.connected = false;
      store.connectionStatus = 'offline';
      st.connected = false;
    },
  }).finally(() => {
    if (st.streamAbort !== controller) return;
    st.streamAbort = null;
  });
}
