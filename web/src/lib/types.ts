export type StatusTone = 'muted' | 'info' | 'accent' | 'success' | 'warning' | 'error';

export type ThemeChoice = 'system' | 'light' | 'dark';
export type PresetChoice = 't3-slate' | 'omarchy' | 'paper';
export type ReasoningEffort = 'none' | 'minimal' | 'low' | 'medium' | 'high' | 'xhigh' | 'max';
export type PermissionMode = 'auto' | 'full' | 'read-only';

export interface StatusChip {
  id: string;
  label: string;
  tone: StatusTone;
}

export interface CommandSpec {
  name: string;
  description: string;
  source?: string;
}

export interface PluginSummary {
  name: string;
  version?: string | null;
  source?: string | null;
  commands?: string[];
  has_capability?: boolean;
}

export interface HealthResponse {
  status: string;
  threadId: string;
  model: string;
  modelDisplayName?: string | null;
  reasoningEffort?: ReasoningEffort | null;
  contextWindow: number | null;
  permissionMode: PermissionMode;
  activeThreads?: string[];
  workspaceName?: string | null;
  workspaceDir?: string | null;
  agentName?: string | null;
  gitBranch?: string | null;
  plugins: PluginSummary[];
  commands: CommandSpec[];
  statusChips: StatusChip[];
}

export interface ModelChoice {
  model_ref: string;
  provider: string;
  source?: string | null;
  context_window?: number | null;
  display_name?: string | null;
}

export interface SessionSummary {
  session_id: string;
  title: string;
  workspace_dir?: string;
  workspace?: string;
  agent_name?: string | null;
  model: string | null;
  reasoning_effort?: ReasoningEffort | null;
  created_at: string;
  updated_at: string;
  message_count: number;
  parent_session_id?: string | null;
}

export interface UsageTotals {
  inputTokens: number;
  outputTokens: number;
  totalTokens: number;
  reasoningTokens: number;
  cachedInputTokens: number;
  lastInputTokens: number;
}

export interface InterruptPrompt {
  id: string;
  reason?: string | null;
  message: string;
  toolCallId?: string | null;
  metadata?: Record<string, unknown> | null;
}

export interface InterruptDecision {
  interrupt_id: string;
  approved: boolean;
  cancelled?: boolean;
  reason?: string | null;
}

export interface AskUserOption {
  label: string;
  description?: string | null;
}

export interface AskUserQuestion {
  question: string;
  header?: string | null;
  options: AskUserOption[];
  multi_select?: boolean;
}

export interface AskUserPrompt {
  request_id: string;
  questions: AskUserQuestion[];
}

export interface A2UIComponent {
  type?: string;
  component?: string;
  [key: string]: unknown;
}

export type NoticeCategory = 'system' | 'subagent' | 'compaction';

export type TranscriptItem =
  | { kind: 'user'; id: string; text: string }
  | { kind: 'assistant'; id: string; text: string; done: boolean }
  | {
      kind: 'reasoning';
      id: string;
      text: string;
      done: boolean;
      startedAtMs?: number | null;
      endedAtMs?: number | null;
    }
  | {
      kind: 'tool';
      id: string;
      name: string;
      argsRaw: string;
      argsComplete: boolean;
      result: string | null;
      status: 'running' | 'done' | 'error';
      startedAtMs?: number | null;
      endedAtMs?: number | null;
      subagentRunId?: string | null;
    }
  | {
      kind: 'a2ui';
      id: string;
      title: string | null;
      components: A2UIComponent[];
      data: Record<string, unknown>;
      raw: Record<string, unknown>;
      patchedAtMs?: number | null;
    }
  | {
      kind: 'mcp-app';
      id: string;
      resourceUri: string;
      toolInput: Record<string, unknown>;
      result: Record<string, unknown>;
      serverId: string | null;
    }
  | {
      kind: 'notice';
      id: string;
      text: string;
      level: 'info' | 'warning' | 'error';
      category?: NoticeCategory;
    };

export interface WireToolCall {
  id: string;
  type: 'function';
  function: {
    name: string;
    arguments: string;
  };
}

export interface WireMessage {
  id: string;
  role: 'user' | 'assistant' | 'tool' | 'system' | 'developer';
  content?: string | null;
  toolCalls?: WireToolCall[];
  toolCallId?: string;
}

export interface AGUIEvent {
  type: string;
  [key: string]: unknown;
}
