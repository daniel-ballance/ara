import { attachmentDraft } from '../attachmentDrafts.svelte';
import { canTriage } from '../threadLifecycle';
import { railState } from '../sidebarRail.svelte';
import { workbenchInternals, SCRATCH_PROJECT_ID } from './workbenchInternals';
import { reqOptsFor } from './connection.svelte';
import { resetToBlankThread, removeThread, threadKey } from './threadRegistry.svelte';
import type {
  HealthResponse,
  ProjectInfo,
  SessionSummary,
  AddProjectInput,
  DirectoryListing,
} from '../types';
import type { ThreadStore } from './thread.svelte';
import type { WorkbenchStore } from './workbench.svelte';
import {
  UnauthorizedError,
  addProject,
  browseDirectories,
  createSession,
  deleteProject,
  deleteSession,
  patchContextInstructions,
  fetchProjects,
  fetchSessions,
  forkSession,
  patchSession,
} from '../agui';
import { SCRATCH_EXPANDED_KEY } from './preferences';

function makeLocalSessionSummary(
  threadId: string,
  thread: ThreadStore | undefined,
  project: ProjectInfo | undefined,
  health: HealthResponse | undefined,
  agentName: string | null,
  title?: string,
): SessionSummary {
  const now = new Date().toISOString();
  return {
    session_id: threadId,
    title: title ?? thread?.title ?? '',
    workspace_dir: project?.path ?? health?.workspaceDir ?? undefined,
    agent_name: agentName,
    model: thread?.modelLabel ?? health?.model ?? null,
    reasoning_effort: thread?.reasoningEffort ?? health?.reasoningEffort ?? null,
    created_at: now,
    updated_at: now,
    message_count: thread?.wireMessages.length ?? 0,
    pinned: thread?.pinned ?? false,
    archived: thread?.archived ?? false,
    worktree_path: thread?.worktreePath ?? null,
    branch: thread?.branch ?? null,
  };
}

function upsertSessionSummary(
  sessions: SessionSummary[],
  summary: SessionSummary,
  fallbackTitle: string,
): SessionSummary[] {
  const index = sessions.findIndex((session) => session.session_id === summary.session_id);
  const existing = sessions[index];
  const merged: SessionSummary = {
    ...existing,
    ...summary,
    title: summary.title || fallbackTitle,
    updated_at: existing && existing.updated_at > summary.updated_at ? existing.updated_at : summary.updated_at,
  };
  return index < 0 ? [merged, ...sessions] : sessions.map((session, i) => i === index ? merged : session);
}

interface ReconcileSessionsOptions {
  projectId: string;
  query?: string;
  existing: SessionSummary[];
  threads: ReadonlyMap<string, ThreadStore>;
  pendingCreates: ReadonlyMap<string, SessionSummary>;
  fallbackSessions: Map<string, SessionSummary>;
  createSummary: (threadId: string) => SessionSummary;
}

function reconcileProjectSessions(
  summaries: SessionSummary[],
  {
    projectId, query, existing, threads, pendingCreates, fallbackSessions, createSummary,
  }: ReconcileSessionsOptions,
): SessionSummary[] {
  const needle = query?.trim().toLowerCase() ?? '';
  const matchesQuery = (summary: SessionSummary) => {
    if (!needle) return true;
    const haystack = [
      summary.title || 'New thread', summary.session_id, summary.model ?? '', summary.branch ?? '',
    ].join(' ').toLowerCase();
    return haystack.includes(needle);
  };
  const merged = summaries.map((summary) => {
    const key = threadKey(projectId, summary.session_id);
    fallbackSessions.delete(key);
    const thread = threads.get(key);
    return !summary.title && thread?.title ? { ...summary, title: thread.title } : summary;
  });
  const seen = new Set(merged.map((summary) => summary.session_id));
  const prefix = threadKey(projectId, '');

  for (const map of [pendingCreates, fallbackSessions]) {
    for (const [key, summary] of map) {
      if (!key.startsWith(prefix) || seen.has(summary.session_id) || !matchesQuery(summary)) continue;
      merged.unshift(summary);
      seen.add(summary.session_id);
    }
  }
  for (const [key, thread] of threads) {
    if (!key.startsWith(prefix) || !thread.isRunning || seen.has(thread.id)) continue;
    const summary = existing.find((item) => item.session_id === thread.id) ?? createSummary(thread.id);
    if (!matchesQuery(summary)) continue;
    merged.unshift(summary);
    seen.add(thread.id);
  }
  return merged;
}

export function ensureProjectExpanded(store: WorkbenchStore, projectId: string) {
  if (!store.collapsedProjects[projectId]) return;
  store.collapsedProjects = { ...store.collapsedProjects, [projectId]: false };
  if (projectId === SCRATCH_PROJECT_ID) {
    store.scratchExpanded = true;
    try {
      localStorage.setItem(SCRATCH_EXPANDED_KEY, 'true');
    } catch {
      // ignore
    }
  }
}

function localSessionSummary(store: WorkbenchStore,
  projectId: string,
  threadId: string,
  opts?: { title?: string },
): SessionSummary {
  const health = store.projectHealth[projectId];
  const project = store.projects.find((item) => item.id === projectId);
  const thread = store[workbenchInternals].registry.threadMap.get(threadKey(projectId, threadId));
  const agent = projectId === SCRATCH_PROJECT_ID ? store[workbenchInternals].chat.lastChatAgent : health?.agentName ?? project?.agent ?? null;
  return makeLocalSessionSummary(threadId, thread, project, health, agent, opts?.title);
}

export function upsertProjectSession(store: WorkbenchStore,
  projectId: string,
  summary: SessionSummary,
  opts?: { preserveLocalTitle?: boolean },
) {
  const list = store.projectSessions[projectId] ?? [];
  const existing = list.find((session) => session.session_id === summary.session_id);
  const thread = store[workbenchInternals].registry.threadMap.get(threadKey(projectId, summary.session_id));
  const fallback = opts?.preserveLocalTitle ? existing?.title || thread?.title || '' : '';
  const next = upsertSessionSummary(list, summary, fallback);
  store.projectSessions = { ...store.projectSessions, [projectId]: next };
}

export function ensureThreadInProjectSessions(store: WorkbenchStore,
  projectId: string,
  thread: ThreadStore,
  opts?: { touchUpdatedAt?: boolean },
) {
  const sessionState = store[workbenchInternals].sessions;
  const key = threadKey(projectId, thread.id);
  const list = store.projectSessions[projectId] ?? [];
  const existing = list.find((s) => s.session_id === thread.id);
  const now = new Date().toISOString();
  const base = existing ?? localSessionSummary(store, projectId, thread.id);
  const nextTitle = base.title || thread.title || '';
  const nextUpdatedAt = opts?.touchUpdatedAt ? now : base.updated_at;
  if (existing && base.title === nextTitle && base.updated_at === nextUpdatedAt) {
    return;
  }
  const updated: SessionSummary = {
    ...base,
    title: nextTitle,
    updated_at: nextUpdatedAt,
    message_count: Math.max(base.message_count, thread.wireMessages.length),
  };
  if (sessionState.pendingSessionCreates.has(key)) {
    sessionState.pendingSessionCreates.set(key, updated);
  }
  if (sessionState.localFallbackSessions.has(key)) {
    sessionState.localFallbackSessions.set(key, updated);
  }
  upsertProjectSession(store, projectId, updated, { preserveLocalTitle: true });
}

export function removeProjectSessionLocal(store: WorkbenchStore, projectId: string, sessionId: string) {
  const sessionState = store[workbenchInternals].sessions;
  const key = threadKey(projectId, sessionId);
  sessionState.pendingSessionCreates.delete(key);
  sessionState.localFallbackSessions.delete(key);
  const list = store.projectSessions[projectId];
  if (!list) return;
  const filtered = list.filter((s) => s.session_id !== sessionId);
  if (filtered.length !== list.length) {
    store.projectSessions = { ...store.projectSessions, [projectId]: filtered };
  }
}

export async function refreshSessions(this: WorkbenchStore, query?: string) {
  await this.refreshSessionsForProject(this.activeProjectId, query);
}

export async function refreshSessionsForProject(this: WorkbenchStore, projectId: string, query?: string) {
  const sessionState = this[workbenchInternals].sessions;
  const request = (sessionState.listRequests.get(projectId) ?? 0) + 1;
  sessionState.listRequests.set(projectId, request);
  if (projectId === this.activeProjectId) this.sessionsLoading = true;
  try {
    const list = await fetchSessions(reqOptsFor(this, projectId), {
      query,
      includeArchived: true,
      limit: query?.trim() ? 200 : 80,
    });
    if (sessionState.listRequests.get(projectId) !== request) return;
    const merged = reconcileProjectSessions(list, {
      projectId, query,
      existing: this.projectSessions[projectId] ?? [],
      threads: this[workbenchInternals].registry.threadMap,
      pendingCreates: sessionState.pendingSessionCreates,
      fallbackSessions: sessionState.localFallbackSessions,
      createSummary: (id) => localSessionSummary(this, projectId, id),
    });
    // A search supplements the cached inbox. It must not evict the open conversation.
    if (query?.trim()) {
      const seen = new Set(merged.map(s => s.session_id));
      merged.push(...(this.projectSessions[projectId] ?? []).filter(s => !seen.has(s.session_id)));
    }
    this.projectSessions = { ...this.projectSessions, [projectId]: merged };
  } catch (err) {
    if (err instanceof UnauthorizedError) this.authRequired = true;
  } finally {
    if (projectId === this.activeProjectId && sessionState.listRequests.get(projectId) === request) this.sessionsLoading = false;
  }
}

export async function startNewThreadInProject(this: WorkbenchStore, projectId: string): Promise<string> {
  const sessionState = this[workbenchInternals].sessions;
  ensureProjectExpanded(this, projectId);
  railState.searchQuery = '';
  if (railState.scopeProjectId && railState.scopeProjectId !== projectId) railState.scopeProjectId = null;
  const current = this.activeThread;
  const summary = this.sessionSummary(projectId, current.id);
  const uploads = attachmentDraft(current);
  // Repeated compose clicks should focus an untouched blank, never overwrite a draft.
  if (projectId === this.activeProjectId && current.hydrated && summary &&
      !summary.title && !summary.message_count && !summary.archived && !summary.pinned &&
      !summary.settled && !summary.snoozed_until && !summary.worktree_path &&
      !current.title && !current.items.length && !current.composerDraft && !current.isRunning &&
      !current.canvasTiles.length && !uploads.pending && !uploads.files.length &&
      (projectId !== SCRATCH_PROJECT_ID || (!this.contextSnapshot?.uploads.length && !this.contextSnapshot?.artifacts.length))) {
    await sessionState.pendingCreatePromises.get(threadKey(projectId, current.id));
    return current.id;
  }
  const newId = resetToBlankThread(this, projectId);
  const key = threadKey(projectId, newId);
  if (projectId === SCRATCH_PROJECT_ID) void this.loadChatAgentChoices();
  const optimistic = localSessionSummary(this, projectId, newId);
  sessionState.pendingSessionCreates.set(key, optimistic);
  upsertProjectSession(this, projectId, optimistic);
  this.announce(`Started new thread in ${this.workspaceName}`);

  const persistPromise = (async () => {
    try {
      if (!this.projectHealth[projectId] && this.hubEnabled) {
        const ok = await this.connectProject(projectId, { wake: true });
        if (!ok) {
          const latest = sessionState.pendingSessionCreates.get(key);
          if (latest) sessionState.localFallbackSessions.set(key, latest);
          return;
        }
      }
      if (!sessionState.pendingSessionCreates.has(key)) return;
      const created = await createSession(reqOptsFor(this, projectId), {
        sessionId: newId,
        ...(projectId === SCRATCH_PROJECT_ID ? { agent: this[workbenchInternals].chat.lastChatAgent } : {}),
      });
      if (!sessionState.pendingSessionCreates.has(key)) return;
      if (created) {
        upsertProjectSession(this, projectId, created, { preserveLocalTitle: true });
        if (projectId === SCRATCH_PROJECT_ID && this.activeProjectId === projectId && this.activeThreadId === newId) {
          void this.refreshWorkspaceFiles();
        }
      } else {
        const latest = sessionState.pendingSessionCreates.get(key) ?? optimistic;
        sessionState.localFallbackSessions.set(key, latest);
      }
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
      } else {
        const latest = sessionState.pendingSessionCreates.get(key);
        if (latest) sessionState.localFallbackSessions.set(key, latest);
      }
    } finally {
      sessionState.pendingSessionCreates.delete(key);
      sessionState.pendingCreatePromises.delete(key);
    }
  })();
  sessionState.pendingCreatePromises.set(key, persistPromise);
  await persistPromise;
  return newId;
}

export async function startQuickWork(this: WorkbenchStore, initialPrompt?: string): Promise<void> {
  const targetProject = this.hubEnabled ? SCRATCH_PROJECT_ID : this.activeProjectId;
  const newId = await this.startNewThreadInProject(targetProject);
  if (
    initialPrompt &&
    initialPrompt.trim() &&
    this.activeProjectId === targetProject &&
    this.activeThreadId === newId
  ) {
    await this.sendPrompt(initialPrompt.trim());
  }
}

export function newSession(this: WorkbenchStore) {
  void this.startNewThreadInProject(this.activeProjectId);
}

export async function openSession(this: WorkbenchStore, sessionId: string, projectId = this.activeProjectId) {
  await this.selectThread(projectId, sessionId);
  const title = this.activeThread.title || 'New thread';
  this.announce(`Opened thread ${title}`);
}

export async function renameSession(this: WorkbenchStore, sessionId: string, title: string, projectId = this.activeProjectId) {
  const cleaned = title.trim();
  if (!cleaned) return;
  try {
    await this[workbenchInternals].sessions.pendingCreatePromises.get(threadKey(projectId, sessionId));
    const updated = await patchSession(reqOptsFor(this, projectId), sessionId, { title: cleaned });
    const ts = this[workbenchInternals].registry.threadMap.get(threadKey(projectId, sessionId));
    if (ts) ts.title = updated.title;
    await this.refreshSessionsForProject(projectId);
    this.syncDocumentTitle();
    this.announce(`Renamed to “${updated.title}”`);
  } catch (err) {
    this.showToast(err instanceof Error ? err.message : String(err), 'error');
  }
}

export async function togglePinSession(this: WorkbenchStore, sessionId: string, projectId = this.activeProjectId) {
  const list = this.projectSessions[projectId] ?? [];
  const current = list.find((s) => s.session_id === sessionId);
  const nextPinned = !current?.pinned;
  try {
    await this[workbenchInternals].sessions.pendingCreatePromises.get(threadKey(projectId, sessionId));
    const updated = await patchSession(reqOptsFor(this, projectId), sessionId, { pinned: nextPinned });
    const ts = this[workbenchInternals].registry.threadMap.get(threadKey(projectId, sessionId));
    if (ts) ts.pinned = Boolean(updated.pinned);
    await this.refreshSessionsForProject(projectId);
    this.announce(nextPinned ? 'Pinned thread' : 'Unpinned thread');
  } catch (err) {
    this.showToast(err instanceof Error ? err.message : String(err), 'error');
  }
}

export async function toggleArchiveSession(this: WorkbenchStore, sessionId: string, projectId = this.activeProjectId) {
  const list = this.projectSessions[projectId] ?? [];
  const current = list.find((s) => s.session_id === sessionId);
  const nextArchived = !current?.archived;
  try {
    await this[workbenchInternals].sessions.pendingCreatePromises.get(threadKey(projectId, sessionId));
    const updated = await patchSession(reqOptsFor(this, projectId), sessionId, {
      archived: nextArchived,
    });
    const ts = this[workbenchInternals].registry.threadMap.get(threadKey(projectId, sessionId));
    if (ts) ts.archived = Boolean(updated.archived);
    await this.refreshSessionsForProject(projectId);
    this.showToast(nextArchived ? 'Archived. Use Show archived threads to restore it.' : 'Conversation restored', 'info');
  } catch (err) {
    this.showToast(err instanceof Error ? err.message : String(err), 'error');
  }
}

export function getSidebarProjectIds(this: WorkbenchStore): string[] {
  const isScratch = (p: ProjectInfo) => p.is_scratch || p.id === SCRATCH_PROJECT_ID;
  return [
    ...this.projects.filter((p) => this.hubEnabled && isScratch(p)),
    ...this.projects.filter((p) => !isScratch(p)),
  ].map((p) => p.id);
}

export function sessionSummary(this: WorkbenchStore, projectId: string, sessionId: string): SessionSummary | undefined {
  return (this.projectSessions[projectId] ?? []).find((s) => s.session_id === sessionId);
}

export async function removeSession(this: WorkbenchStore, sessionId: string, projectId = this.activeProjectId) {
  const sessionState = this[workbenchInternals].sessions;
  const key = threadKey(projectId, sessionId);
  if (!canTriage(this.getThreadStatus(projectId, sessionId)) ||
      this[workbenchInternals].registry.threadMap.get(key)?.isRunning) {
    this.showToast('Stop the current turn before deleting this conversation.', 'warning');
    return;
  }
  const hadLocal =
    sessionState.pendingSessionCreates.has(key) || sessionState.localFallbackSessions.has(key);
  try {
    await sessionState.pendingCreatePromises.get(key);
    const res = await deleteSession(reqOptsFor(this, projectId), sessionId);
    if (!res.ok && !(res.status === 404 && hadLocal)) {
      await this.refreshSessionsForProject(projectId);
      this.showToast(res.detail || `Could not delete thread (HTTP ${res.status})`, 'error');
      return;
    }
    removeProjectSessionLocal(this, projectId, sessionId);
    if (projectId === this.activeProjectId && sessionId === this.activeThreadId) {
      resetToBlankThread(this, projectId);
    }
    removeThread(this, projectId, sessionId);
    await this.refreshSessionsForProject(projectId);
    this.showToast(projectId === SCRATCH_PROJECT_ID ? 'Chat deleted' : 'Thread deleted', 'info');
  } catch (err) {
    if (err instanceof UnauthorizedError) {
      this.authRequired = true;
      return;
    }
    await this.refreshSessionsForProject(projectId);
    this.showToast(err instanceof Error ? err.message : String(err), 'error');
  }
}

export async function forkActiveSession(this: WorkbenchStore, turnIndex?: number | null) {
  const projectId = this.activeProjectId;
  const thread = this.activeThread;
  if (thread.isRunning) {
    this.showToast('Wait for the active run to finish before forking', 'warning');
    return;
  }
  try {
    const data = await forkSession(
      reqOptsFor(this, projectId),
      thread.id,
      undefined,
      turnIndex,
    );
    await this.refreshSessionsForProject(projectId);
    await this.selectThread(projectId, data.summary.session_id);
    this.announce(`Forked thread “${data.summary.title}”`);
  } catch (err) {
    if (err instanceof UnauthorizedError) {
      this.authRequired = true;
      return;
    }
    this.showToast(err instanceof Error ? err.message : String(err), 'error');
  }
}

export async function refreshProjects(this: WorkbenchStore) {
  if (!this.hubEnabled) return;
  try {
    const data = await fetchProjects({ baseUrl: '', token: this.authToken || null });
    this.primaryProjectId = data.primaryProjectId;
    this.projects = data.projects;
  } catch {
    // ignore
  }
}

export async function addProjectWorkspace(this: WorkbenchStore, input: AddProjectInput, instructions?: string): Promise<ProjectInfo> {
  const data = await addProject(
    { baseUrl: '', token: this.authToken || null },
    input,
  );
  this.projects = data.projects;
  this.collapsedProjects = { ...this.collapsedProjects, [data.project.id]: false };
  this.announce(`Added project ${data.project.name}`);
  if (input.mode === 'chat' && instructions?.trim()) {
    try {
      await patchContextInstructions(reqOptsFor(this, data.project.id), instructions);
    } catch (err) {
      this.showToast(`Project added, but instructions could not be saved: ${err instanceof Error ? err.message : String(err)}`, 'error');
    }
  }
  resetToBlankThread(this, data.project.id);
  await this.connectProject(data.project.id, { wake: true });
  return data.project;
}

export async function removeProjectWorkspace(this: WorkbenchStore, projectId: string): Promise<boolean> {
  const connection = this[workbenchInternals].connection;
  try {
    const data = await deleteProject({ baseUrl: '', token: this.authToken || null }, projectId);
    const st = connection.projectInternal.get(projectId);
    st?.streamAbort?.abort();
    connection.projectInternal.delete(projectId);
    this.projects = data.projects;
    if (this.activeProjectId === projectId) {
      resetToBlankThread(this, this.primaryProjectId);
    }
    this.showToast('Project removed from sidebar (files on disk untouched)', 'info');
    return true;
  } catch (err) {
    this.showToast(err instanceof Error ? err.message : String(err), 'error');
    return false;
  }
}

export async function browseFsDirs(this: WorkbenchStore, path?: string | null): Promise<DirectoryListing> {
  return await browseDirectories({ baseUrl: '', token: this.authToken || null }, path);
}
