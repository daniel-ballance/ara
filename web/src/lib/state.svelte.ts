import {
  UnauthorizedError,
  deleteSession,
  fetchHealth,
  fetchModels,
  fetchSessions,
  fetchWorkspaceFiles,
  forkSession,
  reloadPlugins,
  resumeSession,
  setPermissionMode,
  setReasoningEffort,
  streamAguiRun,
  streamBackgroundEvents,
  streamCommand,
  submitAskUserAnswer,
  switchModel,
} from './agui';
import { formatEffortLabel, formatPermissionMode, formatPrettyModel } from './format';
import type {
  A2UIComponent,
  AGUIEvent,
  AskUserPrompt,
  CommandSpec,
  InterruptDecision,
  InterruptPrompt,
  ModelChoice,
  NoticeCategory,
  PermissionMode,
  PluginSummary,
  PresetChoice,
  ReasoningEffort,
  SessionSummary,
  StatusChip,
  ThemeChoice,
  TranscriptItem,
  UsageTotals,
  WireMessage,
} from './types';

export type { PresetChoice, ThemeChoice };

const TOKEN_STORAGE_KEY = 'ara.web.authToken';
const THEME_STORAGE_KEY = 'ara.web.theme';
const PRESET_STORAGE_KEY = 'ara.web.preset';
const SIDEBAR_STORAGE_KEY = 'ara.web.sidebarCollapsed';

function makeId(prefix: string): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `${prefix}-${crypto.randomUUID().slice(0, 10)}`;
  }
  return `${prefix}-${Math.random().toString(36).slice(2, 12)}`;
}

function readStoredToken(): string {
  try {
    return sessionStorage.getItem(TOKEN_STORAGE_KEY) ?? '';
  } catch {
    return '';
  }
}

function readStoredTheme(): ThemeChoice {
  try {
    const val = localStorage.getItem(THEME_STORAGE_KEY);
    if (val === 'light' || val === 'dark' || val === 'system') return val;
  } catch {
    // ignore
  }
  return 'system';
}

function readStoredPreset(): PresetChoice {
  try {
    const val = localStorage.getItem(PRESET_STORAGE_KEY);
    if (val === 't3-slate' || val === 'omarchy' || val === 'paper') return val;
  } catch {
    // ignore
  }
  return 't3-slate';
}

function readStoredSidebarCollapsed(): boolean {
  try {
    return localStorage.getItem(SIDEBAR_STORAGE_KEY) === 'true';
  } catch {
    return false;
  }
}

function looksLikeToolError(content: string): boolean {
  const s = content.trimStart();
  return (
    s.startsWith('Error:') ||
    s.startsWith('ToolError:') ||
    s.startsWith('Denied:') ||
    s.startsWith('Cancelled')
  );
}

function applyJsonPatch(
  doc: Record<string, unknown>,
  ops: Array<Record<string, unknown>>,
): Record<string, unknown> {
  const result = structuredClone(doc);
  for (const opItem of ops) {
    const op = typeof opItem.op === 'string' ? opItem.op : '';
    const path = typeof opItem.path === 'string' ? opItem.path : '';
    if (!path.startsWith('/')) continue;
    const tokens = path
      .slice(1)
      .split('/')
      .map((seg) => seg.replaceAll('~1', '/').replaceAll('~0', '~'));
    if (tokens.length === 0) continue;

    let parent: unknown = result;
    for (let i = 0; i < tokens.length - 1; i++) {
      const seg = tokens[i];
      if (Array.isArray(parent) && /^\d+$/.test(seg)) {
        parent = parent[Number(seg)];
      } else if (parent && typeof parent === 'object') {
        const obj = parent as Record<string, unknown>;
        if (!(seg in obj) || typeof obj[seg] !== 'object' || obj[seg] === null) {
          obj[seg] = {};
        }
        parent = obj[seg];
      } else {
        parent = null;
        break;
      }
    }
    if (!parent || typeof parent !== 'object') continue;
    const leaf = tokens[tokens.length - 1];
    const value = opItem.value !== undefined ? structuredClone(opItem.value) : undefined;

    if (op === 'add' || op === 'replace') {
      if (Array.isArray(parent)) {
        if (leaf === '-') {
          parent.push(value);
        } else if (/^\d+$/.test(leaf)) {
          const idx = Number(leaf);
          if (op === 'add') parent.splice(idx, 0, value);
          else if (idx >= 0 && idx < parent.length) parent[idx] = value;
        }
      } else {
        (parent as Record<string, unknown>)[leaf] = value;
      }
    } else if (op === 'remove') {
      if (Array.isArray(parent) && /^\d+$/.test(leaf)) {
        const idx = Number(leaf);
        if (idx >= 0 && idx < parent.length) parent.splice(idx, 1);
      } else {
        delete (parent as Record<string, unknown>)[leaf];
      }
    }
  }
  return result;
}

export class AraStore {
  items = $state<TranscriptItem[]>([]);
  isRunning = $state(false);
  runStartedAtMs = $state<number | null>(null);
  connected = $state(false);
  authRequired = $state(false);
  connectionError = $state<string | null>(null);
  threadId = $state(makeId('thread'));
  activeSessionTitle = $state<string | null>(null);
  workspaceName = $state('Ara');
  workspaceDir = $state<string | null>(null);
  agentName = $state<string | null>(null);
  gitBranch = $state<string | null>(null);
  modelLabel = $state('connecting…');
  modelDisplayName = $state<string | null>(null);
  reasoningEffort = $state<ReasoningEffort | null>(null);
  contextWindow = $state<number | null>(null);
  permissionMode = $state<PermissionMode>('auto');
  commands = $state<CommandSpec[]>([]);
  plugins = $state<PluginSummary[]>([]);
  statusChips = $state<StatusChip[]>([]);
  sessions = $state<SessionSummary[]>([]);
  models = $state<ModelChoice[]>([]);
  workspaceFiles = $state<string[]>([]);
  modelsLoading = $state(false);
  sessionsLoading = $state(false);
  pendingInterrupts = $state<InterruptPrompt[]>([]);
  pendingAskUser = $state<AskUserPrompt | null>(null);
  usage = $state<UsageTotals>({
    inputTokens: 0,
    outputTokens: 0,
    totalTokens: 0,
    reasoningTokens: 0,
    cachedInputTokens: 0,
    lastInputTokens: 0,
  });
  authToken = $state(readStoredToken());
  theme = $state<ThemeChoice>(readStoredTheme());
  preset = $state<PresetChoice>(readStoredPreset());
  sidebarCollapsed = $state(readStoredSidebarCollapsed());
  composerDraft = $state('');
  liveAnnouncement = $state('');
  toast = $state<{ id: number; text: string; tone: 'info' | 'warning' | 'error' } | null>(null);

  private toastTimer: number | null = null;
  private toastSeq = 0;

  private wireMessages: WireMessage[] = [];
  private activeRunAbort: AbortController | null = null;
  private bgEventsAbort: AbortController | null = null;
  private activeTextId: string | null = null;
  private activeReasoningId: string | null = null;
  private activeToolId: string | null = null;
  private streamToolCalls: Map<string, { id: string; name: string; args: string }> = new Map();
  private streamAssistantText = '';
  private streamAssistantMsgId: string | null = null;

  private get reqOpts() {
    return { baseUrl: '', token: this.authToken || null };
  }

  announce(msg: string) {
    this.liveAnnouncement = '';
    queueMicrotask(() => {
      this.liveAnnouncement = msg;
    });
  }

  showToast(text: string, tone: 'info' | 'warning' | 'error' = 'info') {
    const id = ++this.toastSeq;
    this.toast = { id, text, tone };
    this.announce(text);
    if (typeof window !== 'undefined') {
      if (this.toastTimer !== null) window.clearTimeout(this.toastTimer);
      this.toastTimer = window.setTimeout(() => {
        if (this.toast?.id === id) this.toast = null;
        this.toastTimer = null;
      }, 4200);
    }
  }

  dismissToast() {
    if (this.toastTimer !== null && typeof window !== 'undefined') {
      window.clearTimeout(this.toastTimer);
      this.toastTimer = null;
    }
    this.toast = null;
  }

  setTheme(choice: ThemeChoice) {
    this.theme = choice;
    try {
      localStorage.setItem(THEME_STORAGE_KEY, choice);
    } catch {
      // ignore
    }
    this.applyThemeAttribute();
  }

  setPreset(choice: PresetChoice) {
    this.preset = choice;
    try {
      localStorage.setItem(PRESET_STORAGE_KEY, choice);
    } catch {
      // ignore
    }
    this.applyThemeAttribute();
  }

  toggleSidebar() {
    this.sidebarCollapsed = !this.sidebarCollapsed;
    try {
      localStorage.setItem(SIDEBAR_STORAGE_KEY, String(this.sidebarCollapsed));
    } catch {
      // ignore
    }
  }

  applyThemeAttribute() {
    if (typeof document === 'undefined') return;
    if (this.theme === 'system') {
      document.documentElement.removeAttribute('data-theme');
    } else {
      document.documentElement.setAttribute('data-theme', this.theme);
    }
    if (this.preset === 't3-slate') {
      document.documentElement.removeAttribute('data-preset');
    } else {
      document.documentElement.setAttribute('data-preset', this.preset);
    }
  }

  setAuthToken(token: string) {
    this.authToken = token.trim();
    try {
      if (this.authToken) sessionStorage.setItem(TOKEN_STORAGE_KEY, this.authToken);
      else sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    } catch {
      // ignore
    }
  }

  async connect() {
    this.connectionError = null;
    try {
      const health = await fetchHealth(this.reqOpts);
      this.connected = true;
      this.authRequired = false;
      this.threadId = health.threadId || this.threadId;
      this.modelLabel = health.model || 'unknown';
      this.modelDisplayName = health.modelDisplayName ?? null;
      this.reasoningEffort = health.reasoningEffort ?? null;
      this.contextWindow = health.contextWindow ?? null;
      this.permissionMode = health.permissionMode || 'auto';
      this.workspaceName = health.workspaceName?.trim() || 'Ara';
      this.workspaceDir = health.workspaceDir ?? null;
      this.agentName = health.agentName ?? null;
      this.gitBranch = health.gitBranch ?? null;
      this.commands = health.commands ?? [];
      this.plugins = health.plugins ?? [];
      this.statusChips = health.statusChips ?? [];
      this.announce(
        `Connected to ${this.workspaceName} (${formatPrettyModel(this.modelLabel, this.modelDisplayName)})`,
      );
      void this.refreshSessions();
      void this.loadWorkspaceFiles();
      this.startBackgroundEventLoop();
    } catch (err) {
      this.connected = false;
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        this.connectionError = 'Enter your server Bearer token to connect.';
      } else {
        this.connectionError = err instanceof Error ? err.message : String(err);
      }
    }
  }

  disconnect() {
    this.activeRunAbort?.abort();
    this.bgEventsAbort?.abort();
  }

  async refreshSessions(query?: string) {
    this.sessionsLoading = true;
    try {
      this.sessions = await fetchSessions(this.reqOpts, { query });
      const activeMatch = this.sessions.find((s) => s.session_id === this.threadId);
      if (activeMatch?.title) {
        this.activeSessionTitle = activeMatch.title;
      }
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.authRequired = true;
      }
    } finally {
      this.sessionsLoading = false;
    }
  }

  async loadModels() {
    this.modelsLoading = true;
    try {
      const res = await fetchModels(this.reqOpts);
      this.modelLabel = res.active || this.modelLabel;
      this.models = res.models ?? [];
      if (res.activeDisplayName) {
        this.modelDisplayName = res.activeDisplayName;
      } else {
        const match = this.models.find((m) => m.model_ref === this.modelLabel);
        if (match?.display_name) this.modelDisplayName = match.display_name;
      }
    } catch (err) {
      if (err instanceof UnauthorizedError) this.authRequired = true;
      else {
        this.addNotice(
          `Failed to list models: ${err instanceof Error ? err.message : String(err)}`,
          'error',
        );
      }
    } finally {
      this.modelsLoading = false;
    }
  }

  async selectModel(modelRef: string): Promise<boolean> {
    try {
      const res = await switchModel(this.reqOpts, modelRef);
      this.modelLabel = res.model;
      this.modelDisplayName = res.modelDisplayName ?? null;
      if (res.reasoningEffort !== undefined) {
        this.reasoningEffort = res.reasoningEffort ?? null;
      }
      this.contextWindow = res.contextWindow ?? null;
      const pretty = formatPrettyModel(res.model, this.modelDisplayName);
      this.addNotice(`Switched model to ${pretty}`, 'info');
      this.announce(`Switched model to ${pretty}`);
      return true;
    } catch (err) {
      this.addNotice(
        `Model switch failed: ${err instanceof Error ? err.message : String(err)}`,
        'error',
      );
      return false;
    }
  }

  async setReasoningEffort(effort: ReasoningEffort | null): Promise<boolean> {
    try {
      const res = await setReasoningEffort(this.reqOpts, effort);
      this.reasoningEffort = res.reasoningEffort ?? null;
      this.announce(`Reasoning effort set to ${formatEffortLabel(this.reasoningEffort)}`);
      return true;
    } catch (err) {
      this.addNotice(
        `Reasoning effort update failed: ${err instanceof Error ? err.message : String(err)}`,
        'error',
      );
      return false;
    }
  }

  async setPermissionMode(mode: PermissionMode): Promise<boolean> {
    try {
      const res = await setPermissionMode(this.reqOpts, mode);
      this.permissionMode = res.permissionMode;
      this.announce(`Permission mode set to ${formatPermissionMode(this.permissionMode)}`);
      return true;
    } catch (err) {
      this.addNotice(
        `Permission mode update failed: ${err instanceof Error ? err.message : String(err)}`,
        'error',
      );
      return false;
    }
  }

  async loadWorkspaceFiles(query?: string) {
    try {
      this.workspaceFiles = await fetchWorkspaceFiles(this.reqOpts, { query, limit: 350 });
    } catch {
      // Best-effort autocomplete list
    }
  }

  async openSession(sessionId: string) {
    if (this.isRunning) return;
    try {
      const res = await resumeSession(this.reqOpts, sessionId);
      const { summary, snapshot } = res;
      this.threadId = summary.session_id;
      this.activeSessionTitle = summary.title || summary.session_id.slice(0, 8);
      if (res.model) {
        this.modelLabel = res.model;
        this.modelDisplayName = res.modelDisplayName ?? null;
      } else if (summary.model && summary.model !== this.modelLabel) {
        this.modelLabel = summary.model;
        this.modelDisplayName =
          this.models.find((m) => m.model_ref === summary.model)?.display_name ?? null;
      }
      if (res.reasoningEffort !== undefined) {
        this.reasoningEffort = res.reasoningEffort ?? null;
      } else if (summary.reasoning_effort !== undefined) {
        this.reasoningEffort = summary.reasoning_effort ?? null;
      }
      if (res.contextWindow !== undefined) {
        this.contextWindow = res.contextWindow ?? null;
      }
      this.resetUsage();
      this.applyEvent(snapshot);
      this.syncWireMessagesFromSnapshot(snapshot);
      this.announce(`Resumed ${this.activeSessionTitle}`);
      this.startBackgroundEventLoop();
    } catch (err) {
      this.addNotice(
        `Could not resume session: ${err instanceof Error ? err.message : String(err)}`,
        'error',
      );
    }
  }

  async createFork() {
    if (this.isRunning) return;
    try {
      const { summary, snapshot } = await forkSession(this.reqOpts, this.threadId);
      this.threadId = summary.session_id;
      this.activeSessionTitle = summary.title || summary.session_id.slice(0, 8);
      if (summary.model && summary.model !== this.modelLabel) {
        this.modelLabel = summary.model;
        this.modelDisplayName =
          this.models.find((m) => m.model_ref === summary.model)?.display_name ?? null;
      }
      this.resetUsage();
      this.applyEvent(snapshot);
      this.syncWireMessagesFromSnapshot(snapshot);
      this.addNotice(`Forked thread → ${this.activeSessionTitle}`, 'info');
      void this.refreshSessions();
      this.startBackgroundEventLoop();
    } catch (err) {
      this.addNotice(
        `Fork failed: ${err instanceof Error ? err.message : String(err)}`,
        'error',
      );
    }
  }

  async removeSession(sessionId: string) {
    try {
      const res = await deleteSession(this.reqOpts, sessionId);
      if (!res.ok) {
        const msg = res.detail || `Could not delete session (HTTP ${res.status})`;
        this.showToast(msg, res.status === 409 ? 'warning' : 'error');
        return;
      }
      this.sessions = this.sessions.filter((s) => s.session_id !== sessionId);
      if (this.threadId === sessionId) {
        this.newSession();
      }
      this.showToast('Session deleted', 'info');
    } catch (err) {
      if (err instanceof UnauthorizedError) this.authRequired = true;
      else {
        this.showToast(
          `Delete failed: ${err instanceof Error ? err.message : String(err)}`,
          'error',
        );
      }
    }
  }

  newSession() {
    if (this.isRunning) this.cancelRun();
    this.items = [];
    this.wireMessages = [];
    this.pendingInterrupts = [];
    this.pendingAskUser = null;
    this.threadId = makeId('thread');
    this.activeSessionTitle = null;
    this.resetUsage();
    this.announce('Started a new session');
    this.startBackgroundEventLoop();
  }

  private resetUsage() {
    this.usage = {
      inputTokens: 0,
      outputTokens: 0,
      totalTokens: 0,
      reasoningTokens: 0,
      cachedInputTokens: 0,
      lastInputTokens: 0,
    };
  }

  async submitInput(rawText: string) {
    const text = rawText.trim();
    if (!text || this.isRunning) return;

    if (text.startsWith('/')) {
      const cmdWord = text.split(/\s+/, 1)[0].toLowerCase();
      if (cmdWord === '/clear' || cmdWord === '/new') {
        this.newSession();
        return;
      }
      if (cmdWord === '/reload') {
        try {
          await reloadPlugins(this.reqOpts);
          await this.connect();
          this.addNotice('Reloaded core plugins and commands.', 'info');
        } catch (err) {
          this.addNotice(
            `Reload failed: ${err instanceof Error ? err.message : String(err)}`,
            'error',
          );
        }
        return;
      }
      const isRegistered = this.commands.some((c) => c.name.toLowerCase() === cmdWord);
      if (isRegistered) {
        await this.runSlashCommand(text);
        return;
      }
    }

    if (!this.activeSessionTitle) {
      const compact = text.replace(/\s+/g, ' ');
      this.activeSessionTitle = compact.length > 64 ? `${compact.slice(0, 63)}…` : compact;
    }

    const userMsg: WireMessage = { id: makeId('user'), role: 'user', content: text };
    this.wireMessages.push(userMsg);
    this.items.push({ kind: 'user', id: userMsg.id, text });
    await this.executeRun();
  }

  async triggerA2UIAction(
    surfaceId: string,
    actionId: string,
    label: string,
    payload: Record<string, unknown>,
  ) {
    const prompt = `[A2UI action from surface ${surfaceId}] ${label} (${actionId})${
      Object.keys(payload).length > 0 ? ` payload=${JSON.stringify(payload)}` : ''
    }`;
    await this.submitInput(prompt);
  }

  async submitInterruptDecisions(decisions: InterruptDecision[]) {
    if (this.isRunning) return;
    this.pendingInterrupts = [];
    await this.executeRun(decisions);
  }

  async answerAskUser(
    requestId: string,
    answers: Record<string, string[]>,
    customAnswers: Record<string, string>,
    cancelled = false,
  ) {
    try {
      await submitAskUserAnswer(this.reqOpts, requestId, {
        answers,
        custom_answers: customAnswers,
        cancelled,
      });
      if (this.pendingAskUser?.request_id === requestId) {
        this.pendingAskUser = null;
      }
      this.announce(cancelled ? 'Question dismissed' : 'Answer submitted');
    } catch (err) {
      this.addNotice(
        `Failed to send answer: ${err instanceof Error ? err.message : String(err)}`,
        'error',
      );
    }
  }

  cancelRun() {
    this.activeRunAbort?.abort();
    this.activeRunAbort = null;
    if (this.isRunning) {
      this.isRunning = false;
      this.runStartedAtMs = null;
      // Settle any in-flight tool/reasoning/assistant indicators so spinners stop cleanly.
      const now = Date.now();
      for (const item of this.items) {
        if (item.kind === 'tool' && item.status === 'running') {
          item.status = 'error';
          item.endedAtMs = now;
          if (item.result === null) item.result = 'Cancelled by user';
        } else if (item.kind === 'reasoning' && !item.done) {
          item.done = true;
          item.endedAtMs = now;
        } else if (item.kind === 'assistant' && !item.done) {
          item.done = true;
        }
      }
      this.addNotice('Run cancelled', 'warning');
      this.announce('Run cancelled');
    }
  }

  private async runSlashCommand(command: string) {
    this.isRunning = true;
    this.runStartedAtMs = Date.now();
    this.activeRunAbort = new AbortController();
    try {
      for await (const ev of streamCommand(this.reqOpts, command, this.activeRunAbort.signal)) {
        this.applyEvent(ev);
      }
    } catch (err) {
      if (!(err instanceof DOMException && err.name === 'AbortError')) {
        if (err instanceof UnauthorizedError) this.authRequired = true;
        else this.addNotice(err instanceof Error ? err.message : String(err), 'error');
      }
    } finally {
      this.isRunning = false;
      this.runStartedAtMs = null;
      this.activeRunAbort = null;
    }
  }

  private async executeRun(resume?: InterruptDecision[]) {
    this.isRunning = true;
    this.runStartedAtMs = Date.now();
    this.pendingInterrupts = [];
    this.streamToolCalls.clear();
    this.streamAssistantText = '';
    this.streamAssistantMsgId = null;

    const controller = new AbortController();
    this.activeRunAbort = controller;
    const runId = makeId('run');

    try {
      for await (const ev of streamAguiRun(this.reqOpts, {
        threadId: this.threadId,
        runId,
        messages: [...this.wireMessages],
        resume,
        signal: controller.signal,
      })) {
        this.recordWireEvent(ev);
        this.applyEvent(ev);
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') {
        // Handled in cancelRun()
      } else if (err instanceof UnauthorizedError) {
        this.authRequired = true;
        this.connected = false;
      } else {
        this.addNotice(err instanceof Error ? err.message : String(err), 'error');
      }
    } finally {
      this.flushAssistantWireTurn();
      this.isRunning = false;
      this.runStartedAtMs = null;
      this.activeRunAbort = null;
      for (const item of this.items) {
        if (item.kind === 'assistant' && !item.done) item.done = true;
        if (item.kind === 'reasoning' && !item.done) {
          item.done = true;
          item.endedAtMs ??= Date.now();
        }
      }
      void this.refreshSessions();
    }
  }

  private startBackgroundEventLoop() {
    this.bgEventsAbort?.abort();
    const controller = new AbortController();
    this.bgEventsAbort = controller;
    const targetThread = this.threadId;

    void (async () => {
      let backoffMs = 1000;
      while (!controller.signal.aborted) {
        try {
          for await (const ev of streamBackgroundEvents(
            this.reqOpts,
            targetThread,
            controller.signal,
          )) {
            backoffMs = 1000;
            if (
              ev.type === 'CUSTOM' &&
              ev.name === 'ara.wakeup' &&
              ev.value &&
              typeof ev.value === 'object'
            ) {
              const prompt = String((ev.value as Record<string, unknown>).prompt ?? '').trim();
              if (prompt && !this.isRunning) {
                void this.submitInput(prompt);
              }
              continue;
            }
            this.applyEvent(ev);
          }
        } catch (err) {
          if (controller.signal.aborted) break;
          if (err instanceof UnauthorizedError) {
            this.authRequired = true;
            break;
          }
        }
        if (controller.signal.aborted) break;
        await new Promise((resolve) => setTimeout(resolve, backoffMs));
        backoffMs = Math.min(backoffMs * 2, 15000);
      }
    })();
  }

  private recordWireEvent(ev: AGUIEvent) {
    switch (ev.type) {
      case 'TEXT_MESSAGE_START':
        this.streamAssistantMsgId = String(ev.messageId ?? makeId('asst'));
        break;
      case 'TEXT_MESSAGE_CONTENT':
      case 'TEXT_MESSAGE_CHUNK':
        this.streamAssistantMsgId ??= String(ev.messageId ?? makeId('asst'));
        this.streamAssistantText += String(ev.delta ?? '');
        break;
      case 'TOOL_CALL_START': {
        const id = String(ev.toolCallId ?? makeId('tool'));
        this.streamToolCalls.set(id, {
          id,
          name: String(ev.toolCallName ?? 'tool'),
          args: '',
        });
        break;
      }
      case 'TOOL_CALL_ARGS': {
        const id = String(ev.toolCallId ?? '');
        const entry = this.streamToolCalls.get(id);
        if (entry) entry.args += String(ev.delta ?? '');
        break;
      }
      case 'TOOL_CALL_CHUNK': {
        const id = String(ev.toolCallId ?? this.activeToolId ?? makeId('tool'));
        let entry = this.streamToolCalls.get(id);
        if (!entry) {
          entry = { id, name: String(ev.toolCallName ?? 'tool'), args: '' };
          this.streamToolCalls.set(id, entry);
        }
        if (typeof ev.delta === 'string') entry.args += ev.delta;
        break;
      }
      case 'TOOL_CALL_RESULT': {
        this.flushAssistantWireTurn();
        this.wireMessages.push({
          id: String(ev.messageId ?? makeId('toolres')),
          role: 'tool',
          toolCallId: String(ev.toolCallId ?? ''),
          content: String(ev.content ?? ''),
        });
        break;
      }
    }
  }

  private flushAssistantWireTurn() {
    if (!this.streamAssistantText && this.streamToolCalls.size === 0) return;
    const msg: WireMessage = {
      id: this.streamAssistantMsgId ?? makeId('asst'),
      role: 'assistant',
      content: this.streamAssistantText || null,
    };
    if (this.streamToolCalls.size > 0) {
      msg.toolCalls = Array.from(this.streamToolCalls.values()).map((tc) => ({
        id: tc.id,
        type: 'function',
        function: { name: tc.name, arguments: tc.args },
      }));
    }
    this.wireMessages.push(msg);
    this.streamAssistantText = '';
    this.streamAssistantMsgId = null;
    this.streamToolCalls.clear();
  }

  private syncWireMessagesFromSnapshot(snapshot: AGUIEvent) {
    const raw = Array.isArray(snapshot.messages) ? (snapshot.messages as WireMessage[]) : [];
    this.wireMessages = structuredClone(raw);
  }

  addNotice(
    text: string,
    level: 'info' | 'warning' | 'error' = 'info',
    category: NoticeCategory = 'system',
  ) {
    this.items.push({ kind: 'notice', id: makeId('notice'), text, level, category });
  }

  applyEvent(ev: AGUIEvent) {
    const type = ev.type;
    switch (type) {
      case 'RUN_STARTED':
        this.isRunning = true;
        this.runStartedAtMs ??= Date.now();
        this.pendingInterrupts = [];
        return;

      case 'RUN_FINISHED': {
        this.isRunning = false;
        this.runStartedAtMs = null;
        this.accumulateUsage(ev.usage);
        const outcome = ev.outcome as Record<string, unknown> | undefined;
        if (outcome && Array.isArray(outcome.interrupts) && outcome.interrupts.length > 0) {
          this.pendingInterrupts = (outcome.interrupts as Array<Record<string, unknown>>).map(
            (intr) => ({
              id: String(intr.id ?? makeId('intr')),
              reason: typeof intr.reason === 'string' ? intr.reason : null,
              message: String(intr.message ?? `Approval required (${intr.id})`),
              toolCallId: typeof intr.toolCallId === 'string' ? intr.toolCallId : null,
              metadata:
                intr.metadata && typeof intr.metadata === 'object'
                  ? (intr.metadata as Record<string, unknown>)
                  : null,
            }),
          );
          this.announce('Tool approval requested');
        } else if (outcome && outcome.type === 'cancelled') {
          this.addNotice('Run cancelled', 'warning');
        } else {
          this.announce('Response complete');
        }
        return;
      }

      case 'RUN_ERROR': {
        this.isRunning = false;
        this.runStartedAtMs = null;
        this.accumulateUsage(ev.usage);
        const code = typeof ev.code === 'string' && ev.code ? ` (${ev.code})` : '';
        this.addNotice(`Error${code}: ${String(ev.message ?? 'Run failed')}`, 'error');
        this.announce('Run failed with an error');
        return;
      }

      case 'TEXT_MESSAGE_START': {
        const id = String(ev.messageId ?? makeId('msg'));
        this.activeTextId = id;
        if (!this.items.some((it) => it.id === id)) {
          this.items.push({ kind: 'assistant', id, text: '', done: false });
        }
        return;
      }

      case 'TEXT_MESSAGE_CONTENT':
      case 'TEXT_MESSAGE_CHUNK': {
        const id = String(ev.messageId ?? this.activeTextId ?? makeId('msg'));
        this.activeTextId = id;
        const delta = String(ev.delta ?? '');
        let item = this.items.find((it) => it.id === id && it.kind === 'assistant');
        if (!item) {
          item = { kind: 'assistant', id, text: '', done: false };
          this.items.push(item);
        }
        if (item.kind === 'assistant' && delta) {
          item.text += delta;
        }
        return;
      }

      case 'TEXT_MESSAGE_END': {
        const id = String(ev.messageId ?? this.activeTextId ?? '');
        if (this.activeTextId === id) this.activeTextId = null;
        const item = this.items.find((it) => it.id === id && it.kind === 'assistant');
        if (item && item.kind === 'assistant') item.done = true;
        return;
      }

      case 'REASONING_START':
      case 'REASONING_MESSAGE_START': {
        const id = String(ev.messageId ?? makeId('reason'));
        this.activeReasoningId = id;
        if (!this.items.some((it) => it.id === id)) {
          this.items.push({
            kind: 'reasoning',
            id,
            text: '',
            done: false,
            startedAtMs: typeof ev.timestamp === 'number' ? ev.timestamp : Date.now(),
          });
        }
        return;
      }

      case 'REASONING_MESSAGE_CONTENT':
      case 'REASONING_MESSAGE_CHUNK': {
        const id = String(ev.messageId ?? this.activeReasoningId ?? makeId('reason'));
        this.activeReasoningId = id;
        const delta = String(ev.delta ?? '');
        let item = this.items.find((it) => it.id === id && it.kind === 'reasoning');
        if (!item) {
          item = {
            kind: 'reasoning',
            id,
            text: '',
            done: false,
            startedAtMs: typeof ev.timestamp === 'number' ? ev.timestamp : Date.now(),
          };
          this.items.push(item);
        }
        if (item.kind === 'reasoning' && delta) {
          item.text += delta;
        }
        return;
      }

      case 'REASONING_MESSAGE_END':
      case 'REASONING_END': {
        const id = String(ev.messageId ?? this.activeReasoningId ?? '');
        if (this.activeReasoningId === id) this.activeReasoningId = null;
        const item = this.items.find((it) => it.id === id && it.kind === 'reasoning');
        if (item && item.kind === 'reasoning') {
          item.done = true;
          item.endedAtMs = typeof ev.timestamp === 'number' ? ev.timestamp : Date.now();
        }
        return;
      }

      case 'TOOL_CALL_START': {
        const id = String(ev.toolCallId ?? makeId('tool'));
        this.activeToolId = id;
        if (!this.items.some((it) => it.id === id)) {
          this.items.push({
            kind: 'tool',
            id,
            name: String(ev.toolCallName ?? 'tool'),
            argsRaw: '',
            argsComplete: false,
            result: null,
            status: 'running',
            startedAtMs: Date.now(),
            subagentRunId: typeof ev.subagentRunId === 'string' ? ev.subagentRunId : null,
          });
        }
        return;
      }

      case 'TOOL_CALL_ARGS': {
        const id = String(ev.toolCallId ?? this.activeToolId ?? makeId('tool'));
        const delta = String(ev.delta ?? '');
        let item = this.items.find((it) => it.id === id && it.kind === 'tool');
        if (!item) {
          item = {
            kind: 'tool',
            id,
            name: 'tool',
            argsRaw: '',
            argsComplete: false,
            result: null,
            status: 'running',
            startedAtMs: Date.now(),
          };
          this.items.push(item);
        }
        if (item.kind === 'tool' && delta) {
          item.argsRaw += delta;
        }
        return;
      }

      case 'TOOL_CALL_CHUNK': {
        const id = String(ev.toolCallId ?? this.activeToolId ?? makeId('tool'));
        this.activeToolId = id;
        let item = this.items.find((it) => it.id === id && it.kind === 'tool');
        if (!item) {
          item = {
            kind: 'tool',
            id,
            name: String(ev.toolCallName ?? 'tool'),
            argsRaw: '',
            argsComplete: false,
            result: null,
            status: 'running',
            startedAtMs: Date.now(),
            subagentRunId: typeof ev.subagentRunId === 'string' ? ev.subagentRunId : null,
          };
          this.items.push(item);
        }
        if (item.kind === 'tool' && typeof ev.delta === 'string') {
          item.argsRaw += ev.delta;
        }
        return;
      }

      case 'TOOL_CALL_END': {
        const id = String(ev.toolCallId ?? this.activeToolId ?? '');
        const item = this.items.find((it) => it.id === id && it.kind === 'tool');
        if (item && item.kind === 'tool') item.argsComplete = true;
        return;
      }

      case 'TOOL_CALL_RESULT': {
        const id = String(ev.toolCallId ?? makeId('tool'));
        const content = String(ev.content ?? '');
        const now = Date.now();
        let item = this.items.find((it) => it.id === id && it.kind === 'tool');
        if (!item) {
          item = {
            kind: 'tool',
            id,
            name: 'tool',
            argsRaw: '',
            argsComplete: true,
            result: content,
            status: looksLikeToolError(content) ? 'error' : 'done',
            startedAtMs: now,
            endedAtMs: now,
          };
          this.items.push(item);
        } else if (item.kind === 'tool') {
          item.argsComplete = true;
          item.result = content;
          item.endedAtMs = now;
          item.status = looksLikeToolError(content) ? 'error' : 'done';
        }
        return;
      }

      case 'ACTIVITY_SNAPSHOT': {
        const activityType = String(ev.activityType ?? '');
        const msgId = String(ev.messageId ?? makeId('act'));
        const content =
          ev.content && typeof ev.content === 'object'
            ? (ev.content as Record<string, unknown>)
            : { value: ev.content };

        if (activityType === 'ara.status') {
          const rawChips = Array.isArray(content.chips) ? content.chips : [];
          this.statusChips = rawChips.filter(
            (c): c is StatusChip =>
              Boolean(c && typeof c === 'object' && typeof (c as StatusChip).label === 'string'),
          );
          return;
        }

        if (activityType === 'a2ui') {
          const nextItem: TranscriptItem = {
            kind: 'a2ui',
            id: msgId,
            title: typeof content.title === 'string' ? content.title : null,
            components: Array.isArray(content.components)
              ? (content.components as A2UIComponent[])
              : [],
            data:
              content.data && typeof content.data === 'object'
                ? (content.data as Record<string, unknown>)
                : {},
            raw: structuredClone(content),
          };
          const idx = this.items.findIndex((it) => it.id === msgId);
          if (idx >= 0) {
            if (ev.replace !== false) this.items[idx] = nextItem;
          } else {
            this.items.push(nextItem);
          }
          return;
        }

        if (activityType === 'mcp-apps') {
          const nextItem: TranscriptItem = {
            kind: 'mcp-app',
            id: msgId,
            resourceUri: String(content.resourceUri ?? content.resource_uri ?? 'ui://app'),
            toolInput:
              content.toolInput && typeof content.toolInput === 'object'
                ? (content.toolInput as Record<string, unknown>)
                : {},
            result:
              content.result && typeof content.result === 'object'
                ? (content.result as Record<string, unknown>)
                : {},
            serverId: typeof content.serverId === 'string' ? content.serverId : null,
          };
          const idx = this.items.findIndex((it) => it.id === msgId);
          if (idx >= 0) {
            if (ev.replace !== false) this.items[idx] = nextItem;
          } else {
            this.items.push(nextItem);
          }
          return;
        }

        if (activityType === 'compaction') {
          this.addNotice('Context compacted', 'info', 'compaction');
        }
        return;
      }

      case 'ACTIVITY_DELTA': {
        const msgId = String(ev.messageId ?? '');
        const existing = this.items.find((it) => it.id === msgId && it.kind === 'a2ui');
        if (existing && existing.kind === 'a2ui' && Array.isArray(ev.patch)) {
          // Snapshot deep Svelte 5 $state proxy before structuredClone in applyJsonPatch.
          const plainRaw = $state.snapshot(existing.raw) as Record<string, unknown>;
          const patched = applyJsonPatch(
            plainRaw,
            ev.patch as Array<Record<string, unknown>>,
          );
          existing.raw = patched;
          existing.title = typeof patched.title === 'string' ? patched.title : null;
          existing.components = Array.isArray(patched.components)
            ? (patched.components as A2UIComponent[])
            : [];
          existing.data =
            patched.data && typeof patched.data === 'object'
              ? (patched.data as Record<string, unknown>)
              : {};
          existing.patchedAtMs = Date.now();
        }
        return;
      }

      case 'MESSAGES_SNAPSHOT': {
        this.items = [];
        this.pendingInterrupts = [];
        this.pendingAskUser = null;
        const msgs = Array.isArray(ev.messages) ? (ev.messages as WireMessage[]) : [];
        for (const msg of msgs) {
          if (msg.role === 'user' && msg.content) {
            this.items.push({ kind: 'user', id: msg.id, text: String(msg.content) });
          } else if (msg.role === 'assistant') {
            for (const tc of msg.toolCalls ?? []) {
              this.items.push({
                kind: 'tool',
                id: tc.id,
                name: tc.function.name,
                argsRaw: tc.function.arguments,
                argsComplete: true,
                result: null,
                status: 'done',
              });
            }
            if (msg.content) {
              this.items.push({
                kind: 'assistant',
                id: msg.id,
                text: String(msg.content),
                done: true,
              });
            }
          } else if (msg.role === 'tool' && msg.toolCallId) {
            const existing = this.items.find(
              (it) => it.id === msg.toolCallId && it.kind === 'tool',
            );
            if (existing && existing.kind === 'tool') {
              const res = String(msg.content ?? '');
              existing.result = res;
              existing.status = looksLikeToolError(res) ? 'error' : 'done';
            }
          }
        }
        return;
      }

      case 'CUSTOM': {
        if (ev.name === 'ara.ask_user' && ev.value && typeof ev.value === 'object') {
          this.pendingAskUser = ev.value as AskUserPrompt;
          this.announce('Ara asked a question');
        } else if (ev.name === 'ara.notice' && ev.value && typeof ev.value === 'object') {
          const val = ev.value as Record<string, unknown>;
          const text = String(val.text ?? '').trim();
          const lvl = String(val.level ?? 'info');
          const level = lvl === 'warning' || lvl === 'error' ? lvl : 'info';
          if (text) this.addNotice(text, level);
        }
        return;
      }

      case 'SUBAGENT_STARTED': {
        const desc =
          typeof ev.description === 'string' && ev.description ? `: ${ev.description}` : '';
        this.addNotice(`Subagent started — ${String(ev.name ?? 'agent')}${desc}`, 'info', 'subagent');
        return;
      }

      case 'SUBAGENT_FINISHED':
        this.addNotice(`Subagent finished (${String(ev.subagentRunId ?? '')})`, 'info', 'subagent');
        return;

      case 'SUBAGENT_ERROR':
        this.addNotice(
          `Subagent error (${String(ev.subagentRunId ?? '')}): ${String(ev.message ?? '')}`,
          'error',
          'subagent',
        );
        return;
    }
  }

  private accumulateUsage(rawUsage: unknown) {
    if (!Array.isArray(rawUsage)) return;
    for (const entry of rawUsage) {
      if (!entry || typeof entry !== 'object') continue;
      const e = entry as Record<string, unknown>;
      const inp = Number(e.inputTokens ?? e.input_tokens ?? 0) || 0;
      const out = Number(e.outputTokens ?? e.output_tokens ?? 0) || 0;
      const tot = Number(e.totalTokens ?? e.total_tokens ?? inp + out) || 0;
      const reas = Number(e.reasoningTokens ?? e.reasoning_tokens ?? 0) || 0;
      const cached = Number(e.cachedInputTokens ?? e.cached_input_tokens ?? 0) || 0;
      this.usage.inputTokens += inp;
      this.usage.outputTokens += out;
      this.usage.totalTokens += tot;
      this.usage.reasoningTokens += reas;
      this.usage.cachedInputTokens += cached;
      if (inp > 0) this.usage.lastInputTokens = inp;
    }
  }
}

export const store = new AraStore();
