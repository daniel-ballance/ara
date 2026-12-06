import * as clientPerf from '../client-perf';
import { workbenchInternals, DEFAULT_PROJECT_ID, SCRATCH_PROJECT_ID } from './workbenchInternals';
import { startMultiplexedStream, applyProjectHealth } from './projectStream';
import { parseLocationHash, pushLocationHash, syncThreadStatus, threadKey } from './threadRegistry.svelte';
import { loadActiveCustomizations } from './threadSettings';
import { resetProjectJournal } from './projectJournal';
import { upsertProjectSession } from './projectSessions';
import type { WorkbenchStore, WorkbenchStoreOptions } from './workbench.svelte';
import { isBrowserOffline, isPageVisible, listenForBrowserLifecycle } from './browserLifecycle';
import { UnauthorizedError, fetchHealth, fetchThreadSnapshot, type AGUIRequestOptions } from '../agui';
import type { HealthResponse } from '../types';
import { defaultMakeId as makeId } from './reducer';
import { readPersistedLastRoute } from './preferences';

type ConnectionStatus = 'connected' | 'reconnecting' | 'offline';

export interface ProjectState {
  health: HealthResponse | null;
  runtimeId: string | null;
  lastSeq: number;
  connected: boolean;
  loading: boolean;
  streamAbort: AbortController | null;
}

export class ConnectionState {
  removeBrowserListeners: (() => void) | null = null;
  hasConnectedOnce = false;
  connectInFlight: Promise<boolean> | null = null;
  reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  reconnectBackoffMs: number;
  hydrationRetryTimer: ReturnType<typeof setTimeout> | null = null;
  pausedForBackground = false;
  backgroundStatusTimer: ReturnType<typeof setTimeout> | null = null;
  readonly requestTimeoutMs: number;
  readonly streamOpenTimeoutMs: number;
  readonly streamStallTimeoutMs: number;
  readonly initialBackoffMs: number;
  readonly initialConnectBackoffMs: number;
  projectInternal = new Map<string, ProjectState>();
  connected = $state(false);
  connectionStatus = $state<ConnectionStatus>(isBrowserOffline() ? 'offline' : 'reconnecting');
  authRequired = $state(false);
  connectionError = $state<string | null>(null);

  constructor(opts?: WorkbenchStoreOptions) {
    this.requestTimeoutMs = opts?.requestTimeoutMs ?? 10_000;
    this.streamOpenTimeoutMs = opts?.streamOpenTimeoutMs ?? 8_000;
    this.streamStallTimeoutMs = opts?.streamStallTimeoutMs ?? 45_000;
    this.initialBackoffMs = opts?.initialBackoffMs ?? 800;
    this.initialConnectBackoffMs = opts?.initialBackoffMs ?? 1500;
    this.reconnectBackoffMs = this.initialConnectBackoffMs;
  }
}

export function reqOptsFor(store: WorkbenchStore, projectId: string): AGUIRequestOptions {
  const proj = store.projects.find((p) => p.id === projectId);
  const baseUrl = store.hubEnabled && proj && !proj.is_primary ? proj.baseUrl : '';
  return { baseUrl, token: store.authToken || null };
}

export function activeRequestOptions(store: WorkbenchStore): AGUIRequestOptions {
  return reqOptsFor(store, store.activeProjectId);
}

export function getProjectInternal(store: WorkbenchStore, projectId: string): ProjectState {
  const connection = store[workbenchInternals].connection;
  let st = connection.projectInternal.get(projectId);
  if (!st) {
    st = {
      health: null,
      runtimeId: null,
      lastSeq: 0,
      connected: false,
      loading: false,
      streamAbort: null,
    };
    connection.projectInternal.set(projectId, st);
  }
  return st;
}

function clearReconnectTimer(store: WorkbenchStore) {
  const connection = store[workbenchInternals].connection;
  if (connection.reconnectTimer !== null) {
    clearTimeout(connection.reconnectTimer);
    connection.reconnectTimer = null;
  }
}

export function clearHydrationRetryTimer(store: WorkbenchStore) {
  const connection = store[workbenchInternals].connection;
  if (connection.hydrationRetryTimer !== null) {
    clearTimeout(connection.hydrationRetryTimer);
    connection.hydrationRetryTimer = null;
  }
}

function stopAllStreams(store: WorkbenchStore) {
  const connection = store[workbenchInternals].connection;
  for (const st of connection.projectInternal.values()) {
    st.streamAbort?.abort();
    st.streamAbort = null;
  }
}

export async function fetchWithTimeout<T>(store: WorkbenchStore, fn: (signal: AbortSignal) => Promise<T>, timeoutMs = store[workbenchInternals].connection.requestTimeoutMs): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fn(controller.signal);
  } finally {
    clearTimeout(timer);
  }
}

function scheduleConnectRetry(store: WorkbenchStore) {
  const connection = store[workbenchInternals].connection;
  if (connection.reconnectTimer !== null || store.authRequired || connection.pausedForBackground || !isPageVisible() || isBrowserOffline()) {
    return;
  }
  const delay = connection.reconnectBackoffMs;
  connection.reconnectBackoffMs = Math.min(connection.reconnectBackoffMs * 2, 10_000);
  connection.reconnectTimer = setTimeout(() => {
    connection.reconnectTimer = null;
    if (connection.pausedForBackground || !isPageVisible() || isBrowserOffline() || store.authRequired) return;
    if (!connection.hasConnectedOnce) {
      void store.connect();
    } else {
      void resyncAndReconnectActiveProject(store);
    }
  }, delay);
}

function scheduleHydrationRetry(store: WorkbenchStore, projectId: string, threadId: string) {
  const connection = store[workbenchInternals].connection;
  clearHydrationRetryTimer(store);
  if (store.authRequired || connection.pausedForBackground || !isPageVisible() || isBrowserOffline()) {
    return;
  }
  const delay = connection.reconnectBackoffMs;
  connection.reconnectBackoffMs = Math.min(connection.reconnectBackoffMs * 2, 10_000);
  connection.hydrationRetryTimer = setTimeout(() => {
    connection.hydrationRetryTimer = null;
    if (
      connection.pausedForBackground ||
      !isPageVisible() ||
      isBrowserOffline() ||
      store.authRequired ||
      store.activeProjectId !== projectId ||
      store.activeThreadId !== threadId
    ) {
      return;
    }
    void (async () => {
      const ok = await store.hydrateThread(projectId, threadId);
      if (ok) {
        connection.reconnectBackoffMs = connection.initialConnectBackoffMs;
        store.connected = true;
        store.connectionStatus = 'connected';
        store.connectionError = null;
        store[workbenchInternals].registry.versionCounter++;
        startMultiplexedStream(store, projectId);
      }
    })();
  }, delay);
}

function restoreStandaloneOfflineRoute(store: WorkbenchStore) {
  if (parseLocationHash().threadId) return;
  const saved = readPersistedLastRoute();
  if (!saved) return;
  store.activeProjectId = saved.projectId;
  store.activeThreadId = saved.threadId;
  store.ensureThread(saved.projectId, saved.threadId);
  store[workbenchInternals].registry.versionCounter++;
}

export async function connect(this: WorkbenchStore): Promise<boolean> {
  const connection = this[workbenchInternals].connection;
  if (connection.connectInFlight) return connection.connectInFlight;
  const run = performConnect(this);
  connection.connectInFlight = run;
  try {
    return await run;
  } finally {
    if (connection.connectInFlight === run) {
      connection.connectInFlight = null;
    }
  }
}

async function performConnect(store: WorkbenchStore): Promise<boolean> {
  clientPerf.configure();
  store.applyThemeAttribute();
  installWindowListeners(store);
  clearReconnectTimer(store);
  clearHydrationRetryTimer(store);
  store[workbenchInternals].connection.pausedForBackground = !isPageVisible();

  if (isBrowserOffline()) {
    store.connected = false;
    store.connectionStatus = 'offline';
    store.connectionError = 'Offline — waiting for network connection.';
    if (!store[workbenchInternals].connection.hasConnectedOnce) {
      restoreStandaloneOfflineRoute(store);
    }
    return false;
  }

  store.connectionError = null;
  store.connectionStatus = 'reconnecting';
  try {
    const health = await fetchWithTimeout(store, (signal) =>
      fetchHealth({ baseUrl: '', token: store.authToken || null }, signal),
    );
    store[workbenchInternals].connection.hasConnectedOnce = true;
    store.connected = true;
    store.connectionStatus = 'connected';
    store.authRequired = false;
    store.connectionError = null;
    store[workbenchInternals].connection.reconnectBackoffMs = store[workbenchInternals].connection.initialConnectBackoffMs;

    if (health.hubEnabled && Array.isArray(health.projects) && health.projects.length > 0) {
      store.hubEnabled = true;
      store.primaryProjectId = health.primaryProjectId || health.projects.find((p) => p.is_primary)?.id || DEFAULT_PROJECT_ID;
      store.projects = health.projects;
    } else {
      store.hubEnabled = false;
      store.primaryProjectId = DEFAULT_PROJECT_ID;
      store.projects = [
        {
          id: DEFAULT_PROJECT_ID,
          name: health.workspaceName || 'Ara',
          path: health.workspaceDir || '',
          agent: health.agentName || 'ara',
          is_scratch: false,
          is_primary: true,
          color: 'blue',
          git_branch: health.gitBranch ?? null,
          baseUrl: '',
          workerStatus: 'in-process',
        },
      ];
    }

    const hashRoute = parseLocationHash();
    let effectiveRoute: { projectId?: string; threadId?: string } = hashRoute;
    // Browser tabs and the installed PWA behave the same: a bare `/` reopens the last thread.
    if (!hashRoute.threadId) {
      const saved = readPersistedLastRoute();
      if (saved) {
        const validProject = !store.hubEnabled || store.projects.some((p) => p.id === saved.projectId);
        if (validProject) {
          effectiveRoute = {
            projectId: store.hubEnabled ? saved.projectId : store.primaryProjectId,
            threadId: saved.threadId,
          };
        }
      }
    }

    const targetProject =
      effectiveRoute.projectId && store.projects.some((p) => p.id === effectiveRoute.projectId)
        ? effectiveRoute.projectId
        : store.primaryProjectId;

    store.activeProjectId = targetProject;
    applyProjectHealth(store, store.primaryProjectId, health);
    await store.refreshSessionsForProject(store.primaryProjectId);
    void store.refreshWorkspaceFiles(undefined, store.primaryProjectId);

    // If hash or saved standalone route targeted a secondary project or Scratch, connect it first.
    if (targetProject !== store.primaryProjectId) {
      await store.connectProject(targetProject, { wake: false });
    }

    // Hydrate the active thread BEFORE opening the long-lived SSE stream so HTTP/1.1
    // connection slots are not held by SSE while the initial snapshot is still loading.
    if (effectiveRoute.threadId) {
      await store.selectThread(targetProject, effectiveRoute.threadId);
    } else {
      const freshId = health.threadId || makeId('thread');
      store.activeThreadId = freshId;
      store.ensureThread(targetProject, freshId).hydrated = true;
      store[workbenchInternals].registry.versionCounter++;
      pushLocationHash(store, targetProject, freshId);
      // Reusing the server's default thread: hydrate its existing Canvas tiles immediately.
      if (health.threadId) void store.resyncThreadSurfaces(targetProject, freshId);
    }

    // Hold at most one long-lived SSE stream per tab (active project only).
    if (store.connected) {
      startMultiplexedStream(store, store.activeProjectId);
    }

    if (store.webLayout === 'canvas-first') {
      void store.ensureDefaultCanvasApplied();
    }
    store[workbenchInternals].stage.syncPresence();

    // If Scratch is expanded, pre-load its metadata quietly (without opening a second SSE stream).
    if (store.hubEnabled && store.scratchExpanded && targetProject !== SCRATCH_PROJECT_ID) {
      void store.connectProject(SCRATCH_PROJECT_ID);
    }

    void loadActiveCustomizations(store, targetProject, true);
    store.syncDocumentTitle();
    store.announce(`Connected to ${store.workspaceName}`);
    return true;
  } catch (err) {
    if (err instanceof UnauthorizedError) {
      store.authRequired = true;
      store.connected = false;
      store.connectionStatus = 'offline';
      return false;
    }
    store.connected = false;
    const offline = isBrowserOffline();
    store.connectionStatus = offline ? 'offline' : 'reconnecting';
    store.connectionError = offline
      ? 'Offline — waiting for network connection.'
      : err instanceof Error && err.name === 'AbortError'
        ? 'Timed out connecting to server — retrying…'
        : err instanceof Error
          ? err.message
          : String(err);
    if (!store[workbenchInternals].connection.hasConnectedOnce) {
      restoreStandaloneOfflineRoute(store);
    }
    scheduleConnectRetry(store);
    return false;
  }
}

export function scheduleBackgroundStatusPoll(store: WorkbenchStore) {
  const connection = store[workbenchInternals].connection;
  if (connection.backgroundStatusTimer !== null) return;
  if (connection.pausedForBackground || !isPageVisible()) return;
  const others = backgroundProjectIds(store);
  if (others.length === 0) return;
  const busy = others.some((pid) =>
    Object.entries(store.threadStatusMap).some(
      ([key, status]) => status !== 'idle' && key.startsWith(threadKey(pid, '')),
    ),
  );
  const timer = setTimeout(() => {
    connection.backgroundStatusTimer = null;
    void store.pollBackgroundProjectStatuses().finally(() => scheduleBackgroundStatusPoll(store));
  }, busy ? 4000 : 20000);
  (timer as { unref?: () => void }).unref?.();
  connection.backgroundStatusTimer = timer;
}

function clearBackgroundStatusPoll(store: WorkbenchStore) {
  const connection = store[workbenchInternals].connection;
  if (connection.backgroundStatusTimer !== null) clearTimeout(connection.backgroundStatusTimer);
  connection.backgroundStatusTimer = null;
}

function backgroundProjectIds(store: WorkbenchStore): string[] {
  const ids: string[] = [];
  for (const [pid, st] of store[workbenchInternals].connection.projectInternal) {
    if (pid !== store.activeProjectId && st.connected && st.health?.workerStatus !== "stopped") ids.push(pid);
  }
  return ids;
}

export async function pollBackgroundProjectStatuses(this: WorkbenchStore): Promise<void> {
  if (this[workbenchInternals].connection.pausedForBackground || !isPageVisible() || isBrowserOffline()) return;
  await Promise.all(
    backgroundProjectIds(this).map(async (pid) => {
      let health: HealthResponse;
      try {
        health = await fetchWithTimeout(this, (signal) => fetchHealth(reqOptsFor(this, pid), signal));
      } catch {
        return; // transient; the next poll or an explicit connect reports real failures
      }
      if (pid === this.activeProjectId) return; // became active while the request was in flight
      const prefix = threadKey(pid, '');
      const reported = health.threadStatuses ?? {};
      const before = this.threadStatusMap;
      let finished = false;
      // preserveSeq: no events were consumed, so the catch-up cursor must not move.
      applyProjectHealth(this, pid, health, { preserveSeq: true });
      const next = { ...this.threadStatusMap };
      for (const [key, prev] of Object.entries(before)) {
        if (!key.startsWith(prefix)) continue;
        const tid = key.slice(prefix.length);
        // A thread the server no longer reports has gone idle.
        if (!(tid in reported)) next[key] = 'idle';
        if (prev !== 'idle' && prev !== 'error' && (next[key] === 'idle' || next[key] === 'error')) finished = true;
      }
      this.threadStatusMap = next;
      // A background run ended: its summary now carries the completion the Done status reads.
      if (finished) void this.refreshSessionsForProject(pid);
    }),
  );
  this.syncDocumentTitle();
}

function pauseForBackground(store: WorkbenchStore) {
  store.flushDrafts();
  store[workbenchInternals].stage.pausePresence();
  store[workbenchInternals].connection.pausedForBackground = true;
  clearBackgroundStatusPoll(store);
  clearReconnectTimer(store);
  clearHydrationRetryTimer(store);
  stopAllStreams(store);
}

async function resumeFromBackground(store: WorkbenchStore) {
  const connection = store[workbenchInternals].connection;
  connection.pausedForBackground = false;
  if (isBrowserOffline()) {
    handleOffline(store);
    return;
  }
  if (store.authRequired) return;
  if (!connection.hasConnectedOnce) {
    connection.reconnectBackoffMs = connection.initialConnectBackoffMs;
    await store.connect();
    return;
  }
  await resyncAndReconnectActiveProject(store);
  store[workbenchInternals].stage.syncPresence();
  void store.pollBackgroundProjectStatuses().finally(() => scheduleBackgroundStatusPoll(store));
}

export function handleOffline(store: WorkbenchStore) {
  clearReconnectTimer(store);
  clearHydrationRetryTimer(store);
  stopAllStreams(store);
  store.connected = false;
  store.connectionStatus = 'offline';
  store.connectionError = 'Offline — waiting for network connection.';
}

async function handleOnline(store: WorkbenchStore) {
  const connection = store[workbenchInternals].connection;
  if (connection.pausedForBackground || !isPageVisible() || store.authRequired) return;
  clearReconnectTimer(store);
  clearHydrationRetryTimer(store);
  connection.reconnectBackoffMs = connection.initialConnectBackoffMs;
  if (!connection.hasConnectedOnce) {
    await store.connect();
    return;
  }
  await resyncAndReconnectActiveProject(store);
}

async function resyncAndReconnectActiveProject(store: WorkbenchStore): Promise<void> {
  if (store[workbenchInternals].connection.pausedForBackground || !isPageVisible() || isBrowserOffline() || store.authRequired) {
    return;
  }
  const projectId = store.activeProjectId;
  stopAllStreams(store);
  store.connectionStatus = 'reconnecting';
  try {
    const health = await fetchWithTimeout(store, (signal) =>
      fetchHealth(reqOptsFor(store, projectId), signal),
    );
    if (store[workbenchInternals].connection.pausedForBackground || !isPageVisible()) return;
    const st = getProjectInternal(store, projectId);
    if (typeof health.lastSeq === 'number' && st.lastSeq > 0 && health.lastSeq < st.lastSeq) {
      resetProjectJournal(store, projectId);
    }
    // Preserve `st.lastSeq` across reconnects so `/threads/events?after=<lastSeq>` replays
    // every missed event (while ThreadStore deduplicates against the refreshed snapshot).
    applyProjectHealth(store, projectId, health, { preserveSeq: true });
    store.connected = true;
    store.connectionStatus = 'connected';
    store.connectionError = null;
    store[workbenchInternals].connection.reconnectBackoffMs = store[workbenchInternals].connection.initialConnectBackoffMs;
    await resyncAfterReconnect(store, projectId);
    if (store.activeProjectId === projectId && !store[workbenchInternals].connection.pausedForBackground && isPageVisible()) {
      startMultiplexedStream(store, projectId);
    }
  } catch (err) {
    if (err instanceof UnauthorizedError) {
      store.authRequired = true;
      store.connected = false;
      store.connectionStatus = 'offline';
      return;
    }
    store.connected = false;
    const offline = isBrowserOffline();
    store.connectionStatus = offline ? 'offline' : 'reconnecting';
    store.connectionError = offline
      ? 'Offline — waiting for network connection.'
      : 'Connection lost — reconnecting…';
    scheduleConnectRetry(store);
  }
}

export async function resyncAfterReconnect(store: WorkbenchStore, projectId: string, { probe = false } = {}): Promise<void> {
  const registry = store[workbenchInternals].registry;
  if (probe && store.hubEnabled && projectId !== store.primaryProjectId) {
    try {
      const health = await fetchWithTimeout(store, (signal) => fetchHealth(reqOptsFor(store, projectId), signal));
      applyProjectHealth(store, projectId, health, { preserveSeq: true, rehydrateOnRestart: false });
    } catch {
      return;
    }
  }
  void store.refreshSessionsForProject(projectId);
  if (projectId !== store.activeProjectId) return;
  if (store.projectHealth[projectId]?.workerStatus === 'stopped') return;
  void store.refreshContext();
  const threadId = store.activeThreadId;
  if (store[workbenchInternals].runCommands.fallbackRunAborts.has(threadKey(projectId, threadId))) return;
  const thread = registry.threadMap.get(threadKey(projectId, threadId));
  const isKnownSession = (store.projectSessions[projectId] ?? []).some((s) => s.session_id === threadId);
  const hasActivity = Boolean(thread && (thread.items.length > 0 || thread.isRunning || !thread.hydrated));
  if (isKnownSession || hasActivity) {
    await store.hydrateThread(projectId, threadId);
    registry.versionCounter++;
  }
}

function installWindowListeners(store: WorkbenchStore) {
  const connection = store[workbenchInternals].connection;
  connection.removeBrowserListeners ??= listenForBrowserLifecycle({
    onHashChange: () => {
      const route = parseLocationHash();
      if (!route.threadId) return;
      const projectId = route.projectId || store.activeProjectId;
      if (projectId !== store.activeProjectId || route.threadId !== store.activeThreadId) {
        void store.selectThread(projectId, route.threadId);
      }
    },
    onBeforeUnload: (event) => {
      store.flushDrafts();
      // Only warn if a non-detached fallback stream is active.
      if (store[workbenchInternals].runCommands.fallbackRunAborts.size > 0) event.preventDefault();
    },
    onPause: () => pauseForBackground(store),
    onResume: (event) => {
      if (!event || (isPageVisible() && (event.persisted || connection.pausedForBackground || !store.connected))) {
        void resumeFromBackground(store);
      }
    },
    onOnline: () => { void handleOnline(store); },
    onOffline: () => handleOffline(store),
  });
}

export function disconnect(this: WorkbenchStore) {
  const connection = this[workbenchInternals].connection;
  const runCommands = this[workbenchInternals].runCommands;
  this.flushDrafts();
  // Synchronously invalidate Canvas work still queued behind the lazy chunk (no PATCH after disconnect).
  this[workbenchInternals].canvas.reset();
  this[workbenchInternals].stage.dispose();
  clearBackgroundStatusPoll(this);
  clearReconnectTimer(this);
  clearHydrationRetryTimer(this);
  this.customizations.dispose();
  clientPerf.resetQueueForAuthChange();
  stopAllStreams(this);
  for (const ac of runCommands.fallbackRunAborts.values()) {
    ac.abort();
  }
  runCommands.fallbackRunAborts.clear();
  connection.removeBrowserListeners?.();
  connection.removeBrowserListeners = null;
}

export async function hydrateThread(this: WorkbenchStore, projectId: string, threadId: string): Promise<boolean> {
  const thread = this.ensureThread(projectId, threadId);
  try {
    await thread.hydrate(
      fetchWithTimeout(this, async (signal) => {
        const snapshot = await fetchThreadSnapshot(reqOptsFor(this, projectId), threadId, signal);
        if (snapshot.summary) upsertProjectSession(this, projectId, snapshot.summary);
        return snapshot;
      }),
    );
    syncThreadStatus(this, projectId, threadId, thread.status);
    return true;
  } catch (err) {
    if (err instanceof UnauthorizedError) {
      this.authRequired = true;
      return false;
    }
    // If an unhydrated active thread stalled or could not reach the server, surface a clear
    // disconnected/retrying state instead of leaving a misleading empty "Getting started" screen.
    if (
      this[workbenchInternals].connection.hasConnectedOnce &&
      projectId === this.activeProjectId &&
      threadId === this.activeThreadId &&
      !thread.hydrated
    ) {
      const offline = isBrowserOffline();
      this.connected = false;
      this.connectionStatus = offline ? 'offline' : 'reconnecting';
      this.connectionError = offline
        ? 'Offline — waiting for network connection.'
        : err instanceof Error && err.name === 'AbortError'
          ? 'Timed out loading thread (too many open tabs or server busy) — retrying…'
          : 'Could not load thread — retrying…';
      scheduleHydrationRetry(this, projectId, threadId);
    }
    return false;
  }
}
