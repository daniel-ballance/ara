import { workbenchInternals, SCRATCH_PROJECT_ID } from './workbenchInternals';
import { activeRequestOptions, reqOptsFor } from './connection.svelte';
import { upsertProjectSession } from './projectSessions';
import type { WorkbenchStore } from './workbench.svelte';
import {
  UnauthorizedError,
  createSession,
  fetchAgents,
  fetchContext,
  fetchWorkspaceFiles,
  type AGUIRequestOptions,
} from '../agui';
import type { AgentChoice, ContextSnapshot, ProjectMode } from '../types';
import { LAST_CHAT_AGENT_KEY, readLocalPreference, writeLocalPreference } from './preferences';
import { threadKey } from './threadRegistry.svelte';

export class ChatContextState {
  contextRequest = 0;
  contextSnapshotKey = "";
  lastChatAgent = $state(readLocalPreference(LAST_CHAT_AGENT_KEY) || 'py');
  chatAgentOverrides = $state<Record<string, string>>({});
  contextDrawerOpen = $state(false);
  contextSnapshot = $state<ContextSnapshot | null>(null);
  contextError = $state<string | null>(null);
  contextLoading = $state(false);
  chatAgentChoices = $state<AgentChoice[]>([]);
  filesDrawerOpen = $state(false);
  projectFiles = $state<Record<string, string[]>>({});
}

export function getProjectMode(this: WorkbenchStore): ProjectMode {
  return this.activeProject?.mode ?? this.projectHealth[this.activeProjectId]?.projectMode ??
    (this.activeProjectId === SCRATCH_PROJECT_ID ? 'chat' : 'code');
}

export function getChatAgent(this: WorkbenchStore): string {
  return chatAgentFor(this, this.activeThreadId);
}

export function chatAgentFor(store: WorkbenchStore, threadId: string): string {
  const chat = store[workbenchInternals].chat;
  const summary = (store.projectSessions[SCRATCH_PROJECT_ID] ?? []).find((session) => session.session_id === threadId);
  if (summary?.message_count && summary.agent_name) return summary.agent_name;
  return chat.chatAgentOverrides[threadId] ?? summary?.agent_name ?? chat.lastChatAgent;
}

export function getContextRequestOptions(this: WorkbenchStore): AGUIRequestOptions { return activeRequestOptions(this); }

export function getContextThreadId(this: WorkbenchStore): string | undefined {
  return this.activeProjectId === SCRATCH_PROJECT_ID ? this.activeThreadId : undefined;
}

export function getContextKey(this: WorkbenchStore): string {
  return threadKey(this.activeProjectId, this.contextThreadId ?? '');
}

export async function loadAgentChoices(this: WorkbenchStore, path?: string): Promise<AgentChoice[]> {
  return fetchAgents({ baseUrl: '', token: this.authToken || null }, path);
}

export async function loadChatAgentChoices(this: WorkbenchStore): Promise<void> {
  try {
    this.chatAgentChoices = await fetchAgents(reqOptsFor(this, SCRATCH_PROJECT_ID));
  } catch (err) {
    this.showToast(err instanceof Error ? err.message : String(err), 'error');
  }
}

export function selectChatAgent(this: WorkbenchStore, agent: string) {
  const chat = this[workbenchInternals].chat;
  chat.chatAgentOverrides = { ...chat.chatAgentOverrides, [this.activeThreadId]: agent };
  chat.lastChatAgent = agent;
  writeLocalPreference(LAST_CHAT_AGENT_KEY, agent);
  const threadId = this.activeThreadId;
  const projectId = this.activeProjectId;
  const key = threadKey(projectId, threadId);
  const previousCreate = this[workbenchInternals].sessions.pendingCreatePromises.get(key) ?? Promise.resolve();
  void previousCreate.then(async () => {
    if (chat.chatAgentOverrides[threadId] !== agent) return;
    try {
      const summary = await createSession(reqOptsFor(this, projectId), { sessionId: threadId, agent });
      if (summary && chat.chatAgentOverrides[threadId] === agent) upsertProjectSession(this, projectId, summary);
    } catch (err) {
      this.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
  });
}

export async function refreshContext(this: WorkbenchStore, reset = false): Promise<void> {
  if (this.projectMode !== 'chat') return;
  const request = ++this[workbenchInternals].chat.contextRequest;
  const scope = this.contextKey;
  this.contextLoading = true;
  if (reset || scope !== this[workbenchInternals].chat.contextSnapshotKey) this.contextSnapshot = null;
  this[workbenchInternals].chat.contextSnapshotKey = scope;
  this.contextError = null;
  try {
    const data = await fetchContext(activeRequestOptions(this), this.contextThreadId);
    if (request === this[workbenchInternals].chat.contextRequest && scope === this.contextKey) this.contextSnapshot = data;
  } catch (err) {
    if (request === this[workbenchInternals].chat.contextRequest) this.contextError = err instanceof Error ? err.message : String(err);
  } finally {
    if (request === this[workbenchInternals].chat.contextRequest) this.contextLoading = false;
  }
}

export function toggleFilesDrawer(this: WorkbenchStore) {
  this.contextDrawerOpen = false;
  this.filesDrawerOpen = !this.filesDrawerOpen;
}

export function getWorkspaceFiles(this: WorkbenchStore): string[] {
  const key = this.activeProjectId === SCRATCH_PROJECT_ID
    ? threadKey(this.activeProjectId, this.activeThreadId)
    : this.activeProjectId;
  return this.projectFiles[key] ?? [];
}

export async function refreshWorkspaceFiles(this: WorkbenchStore, query?: string, projectId = this.activeProjectId) {
  try {
    const threadId = projectId === this.activeProjectId ? this.activeThreadId : undefined;
    if (projectId === SCRATCH_PROJECT_ID && threadId === undefined) return;
    const files = await fetchWorkspaceFiles(reqOptsFor(this, projectId), { query, limit: 250, threadId });
    if (threadId !== undefined && (projectId !== this.activeProjectId || threadId !== this.activeThreadId)) return;
    const key = projectId === SCRATCH_PROJECT_ID && threadId ? threadKey(projectId, threadId) : projectId;
    this.projectFiles = { ...this.projectFiles, [key]: files };
  } catch (err) {
    if (err instanceof UnauthorizedError) this.authRequired = true;
  }
}
