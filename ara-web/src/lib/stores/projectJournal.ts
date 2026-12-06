import * as clientPerf from '../client-perf';
import { getProjectInternal, resyncAfterReconnect, reqOptsFor } from './connection.svelte';
import { workbenchInternals, SCRATCH_PROJECT_ID } from './workbenchInternals';
import { applyProjectHealth } from './projectStream';
import { loadActiveCustomizations } from './threadSettings';
import {
  upsertProjectSession,
  removeProjectSessionLocal,
  ensureThreadInProjectSessions,
} from './projectSessions';
import { syncThreadStatus, threadKey } from './threadRegistry.svelte';
import {
  streamMultiplexedThreadEvents,
  UnauthorizedError,
  type AGUIRequestOptions,
  fetchHealth,
} from '../agui';
import type { AGUIEvent, PluginLoadError, PluginSummary, SessionSummary, StatusChip } from '../types';
import { abortableDelay } from './browserLifecycle';
import type { WorkbenchStore } from './workbench.svelte';
import {
  CANVAS_ACTIVITY_EVENT_NAME,
  CANVAS_PRESENCE_EVENT_NAME,
  JOURNAL_GAP_EVENT_NAME,
  PLUGINS_RELOADED_EVENT_NAME,
  QUEUE_UPDATED_EVENT_NAME,
  SESSION_DELETED_EVENT_NAME,
  SESSION_UPDATED_EVENT_NAME,
  STATUS_ACTIVITY_TYPE,
  STEER_DELIVERED_EVENT_NAME,
  THREAD_STATUS_EVENT_NAME,
  USER_SUBMITTED_EVENT_NAME,
} from '../protocol';

interface JournalOptions {
  signal: AbortSignal;
  cursor: { lastSeq: number; runtimeId: string | null };
  requestOptions: () => AGUIRequestOptions;
  initialBackoffMs: number;
  openTimeoutMs: number;
  stallTimeoutMs: number;
  canConnect: () => boolean;
  onOpen: (hadDropped: boolean) => void;
  onEvent: (event: AGUIEvent) => void;
  onDrop: (timedOutOpening: boolean) => void;
  onUnauthorized: () => void;
}

export async function followProjectJournal({
  signal, cursor, requestOptions, initialBackoffMs, openTimeoutMs, stallTimeoutMs,
  canConnect, onOpen, onEvent, onDrop, onUnauthorized,
}: JournalOptions): Promise<void> {
  let backoffMs = initialBackoffMs;
  let hadDropped = false;
  while (!signal.aborted && canConnect()) {
    const attempt = new AbortController();
    const abortAttempt = () => attempt.abort();
    signal.addEventListener('abort', abortAttempt, { once: true });

    let timedOutOpening = false;
    const openTimer = setTimeout(() => {
      timedOutOpening = true;
      attempt.abort();
    }, openTimeoutMs);
    let stallTimer: ReturnType<typeof setTimeout> | undefined;
    function armStallWatchdog() {
      clearTimeout(stallTimer);
      stallTimer = setTimeout(abortAttempt, stallTimeoutMs);
    }

    try {
      for await (const event of streamMultiplexedThreadEvents(
        requestOptions(),
        cursor.lastSeq,
        attempt.signal,
        {
          runtimeId: cursor.runtimeId,
          onOpen: () => {
            clearTimeout(openTimer);
            backoffMs = initialBackoffMs;
            armStallWatchdog();
            onOpen(hadDropped);
            hadDropped = false;
          },
          onActivity: armStallWatchdog,
        },
      )) {
        backoffMs = initialBackoffMs;
        if (typeof event.seq === 'number') {
          if (event.seq <= cursor.lastSeq) continue;
          cursor.lastSeq = event.seq;
        }
        onEvent(event);
      }
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof UnauthorizedError) {
        onUnauthorized();
        return;
      }
    } finally {
      clearTimeout(openTimer);
      clearTimeout(stallTimer);
      signal.removeEventListener('abort', abortAttempt);
    }

    if (signal.aborted) return;
    hadDropped = true;
    onDrop(timedOutOpening);
    if (!canConnect()) break;
    await abortableDelay(backoffMs, signal);
    backoffMs = Math.min(backoffMs * 2, 10_000);
  }
}

const JOURNAL_BOOKKEEPING = new Set([
  USER_SUBMITTED_EVENT_NAME, THREAD_STATUS_EVENT_NAME, QUEUE_UPDATED_EVENT_NAME, STEER_DELIVERED_EVENT_NAME,
]);

export function resetProjectJournal(store: WorkbenchStore, projectId: string) {
  getProjectInternal(store, projectId).lastSeq = 0;
  const prefix = threadKey(projectId, '');
  const isActiveProject = projectId === store.activeProjectId;
  for (const [key, thread] of store[workbenchInternals].registry.threadMap) {
    if (!key.startsWith(prefix)) continue;
    thread.resetSequence();
    if (!isActiveProject || thread.id !== store.activeThreadId) thread.hydrated = false;
  }
  const statuses = { ...store.threadStatusMap };
  for (const key of Object.keys(statuses)) {
    if (key.startsWith(prefix)) statuses[key] = 'idle';
  }
  store.threadStatusMap = statuses;
  store.syncDocumentTitle();
}

export function handleProjectEvent(store: WorkbenchStore, projectId: string, ev: AGUIEvent) {
  const registry = store[workbenchInternals].registry;
  const runCommands = store[workbenchInternals].runCommands;
  const type = String(ev.type || '');
  if (type === 'CUSTOM' && String(ev.name || '') === JOURNAL_GAP_EVENT_NAME) {
    const gap = (ev.value ?? {}) as Record<string, unknown>;
    const wasSleeping = store.projectHealth[projectId]?.workerStatus === 'stopped';
    const interrupted = gap.restarted === true && projectId === store.activeProjectId && store.activeThread.isRunning;
    if (gap.restarted === true) resetProjectJournal(store, projectId);
    if (interrupted) {
      store.activeThread.applyEvent({ type: 'RUN_ERROR', message: 'The project worker restarted during this turn.' }, { isActive: true });
      store.showToast('The project worker restarted during this turn.', 'error');
    }
    if (typeof gap.runtimeId === 'string') {
      const state = getProjectInternal(store, projectId);
      state.runtimeId = gap.runtimeId;
    }
    // Older workers omit the runtime identity and cannot recover a partial transcript.
    if ((!interrupted || typeof gap.runtimeId === "string") && projectId === store.activeProjectId) {
      void resyncAfterReconnect(store, projectId, { probe: wasSleeping });
    } else {
      void store.refreshSessionsForProject(projectId);
    }
    return;
  }

  // Handle project-wide broadcasts BEFORE `if (!tid) return;`!
  if (type === 'CUSTOM' && String(ev.name || '') === PLUGINS_RELOADED_EVENT_NAME) {
    const val = (ev.value ?? {}) as Record<string, unknown>;
    const health = store.projectHealth[projectId];
    if (health) {
      store.projectHealth = {
        ...store.projectHealth,
        [projectId]: {
          ...health,
          plugins: Array.isArray(val.plugins) ? (val.plugins as PluginSummary[]) : health.plugins,
          pluginErrors: Array.isArray(val.errors) ? (val.errors as PluginLoadError[]) : health.pluginErrors,
          untrustedWorkspace:
            typeof val.untrusted_workspace === 'boolean'
              ? val.untrusted_workspace
              : health.untrustedWorkspace,
          untrustedItems: Array.isArray(val.untrusted_items)
            ? (val.untrusted_items as string[])
            : health.untrustedItems,
        },
      };
    }
    void fetchHealth(reqOptsFor(store, projectId))
      .then((h) => applyProjectHealth(store, projectId, h))
      .catch(() => {});
    if (projectId === store.activeProjectId) {
      void loadActiveCustomizations(store, projectId, true);
    }
    store.customizations.dispatchEvent(projectId, ev);
    return;
  }

  if (type === 'CUSTOM' && String(ev.name || '') === SESSION_UPDATED_EVENT_NAME) {
    const val = (ev.value ?? {}) as { summary?: SessionSummary };
    if (val.summary?.session_id) {
      const key = threadKey(projectId, val.summary.session_id);
      store[workbenchInternals].sessions.localFallbackSessions.delete(key);
      const ts = registry.threadMap.get(key);
      if (ts && val.summary.title && !ts.title) {
        ts.title = val.summary.title;
        if (projectId === store.activeProjectId && val.summary.session_id === store.activeThreadId) {
          store.syncDocumentTitle();
        }
      }
      upsertProjectSession(store, projectId, val.summary, { preserveLocalTitle: true });
    }
    store.customizations.dispatchEvent(projectId, ev);
    return;
  }

  if (type === 'CUSTOM' && String(ev.name || '') === SESSION_DELETED_EVENT_NAME) {
    const val = (ev.value ?? {}) as { sessionId?: string };
    if (typeof val.sessionId === 'string' && val.sessionId) {
      removeProjectSessionLocal(store, projectId, val.sessionId);
    }
    store.customizations.dispatchEvent(projectId, ev);
    return;
  }

  if (type === 'ACTIVITY_SNAPSHOT' && String(ev.activityType ?? '') === STATUS_ACTIVITY_TYPE) {
    const chips = Array.isArray((ev.content as Record<string, unknown> | undefined)?.chips)
      ? ((ev.content as Record<string, unknown>).chips as StatusChip[])
      : [];
    const health = store.projectHealth[projectId];
    if (health) {
      store.projectHealth = {
        ...store.projectHealth,
        [projectId]: { ...health, statusChips: chips },
      };
    }
    if (projectId === store.activeProjectId) {
      store.activeThread.statusChips = chips;
    }
    store.customizations.dispatchEvent(projectId, ev);
    return;
  }

  store.customizations.dispatchEvent(projectId, ev);

  const tid =
    typeof ev.threadId === 'string' && ev.threadId
      ? ev.threadId
      : typeof (ev.value as Record<string, unknown> | undefined)?.threadId === 'string'
        ? String((ev.value as Record<string, unknown>).threadId)
        : null;
  if (!tid) return;

  if (runCommands.fallbackRunAborts.has(threadKey(projectId, tid))) return;
  if (ev.runId) {
    if (runCommands.pendingRunStarts.has(ev.runId)) runCommands.pendingRunStarts.set(ev.runId, true);
    // Journal bookkeeping shares run IDs but is not part of the AG-UI turn stream.
    if (type !== 'CUSTOM' || !JOURNAL_BOOKKEEPING.has(String(ev.name))) {
      clientPerf.recordFirstEvent(ev.runId);
    }
  }

  const isActive = projectId === store.activeProjectId && tid === store.activeThreadId;
  if (
    type === 'CUSTOM' &&
    String(ev.name || '') === CANVAS_ACTIVITY_EVENT_NAME &&
    ev.value &&
    typeof ev.value === 'object'
  ) {
    store[workbenchInternals].stage.handleCanvasActivity(projectId, tid, ev.value as import('../types').CanvasActivityEvent);
    return;
  }
  if (type === 'CUSTOM' && String(ev.name || '') === CANVAS_PRESENCE_EVENT_NAME && ev.value && typeof ev.value === 'object') {
    store[workbenchInternals].stage.handleCanvasPresence(projectId, tid, ev.value as import('../types').CanvasPresenceEvent);
    return;
  }
  const thread = store.ensureThread(projectId, tid);
  thread.applyEvent(ev, {
    isActive,
    onNotice: (msg) => {
      if (isActive) store.announce(msg);
    },
    onCanvasCommit: (commit, status) => {
      store[workbenchInternals].stage.handleCanvasCommit(projectId, tid, commit, status);
    },
  });
  syncThreadStatus(store, projectId, tid, thread.status);
  if (
    type === 'RUN_STARTED' ||
    (type === 'CUSTOM' && String(ev.name || '') === USER_SUBMITTED_EVENT_NAME)
  ) {
    ensureThreadInProjectSessions(store, projectId, thread);
  }
  if (type === 'RUN_FINISHED' || type === 'RUN_ERROR') {
    if (ev.runId) clientPerf.finishRun(ev.runId);
    void store.refreshSessionsForProject(projectId);
    if (isActive) {
      registry.versionCounter++;
      void store.refreshContext();
      if (projectId === SCRATCH_PROJECT_ID) void store.refreshWorkspaceFiles();
    }
  }
}
