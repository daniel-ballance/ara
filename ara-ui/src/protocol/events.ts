import type { A2UISurfaceState } from './surface';
import { type UserContentPart, type UserAttachmentPreview } from './sessions';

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

interface AskUserOption {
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
  approval_tool?: string;
  request_id: string;
  questions: AskUserQuestion[];
}

export type NoticeCategory = 'system' | 'subagent' | 'compaction';

export type TranscriptItem =
  | { kind: 'user'; id: string; text: string; attachments?: UserAttachmentPreview[] }
  | {
      kind: 'surface-action';
      id: string;
      instanceId: string;
      surfaceId: string;
      title: string;
      actionId: string;
      label: string;
      mode: 'steer' | 'turn';
    }
  | {
      kind: 'assistant';
      id: string;
      text: string;
      done: boolean;
      perfRunId?: string;
      completedAtMs?: number | null;
    }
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
      surface: A2UISurfaceState;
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

interface WireToolCall {
  id: string;
  type: 'function';
  function: {
    name: string;
    arguments: string;
  };
}

export interface WireMessage {
  id: string;
  role: 'user' | 'assistant' | 'tool' | 'system' | 'developer' | 'activity';
  content?: string | UserContentPart[] | Record<string, unknown> | null;
  toolCalls?: WireToolCall[];
  toolCallId?: string;
  activityType?: string;
  activity_type?: string;
}

export interface AGUIEvent {
  type: string;
  seq?: number;
  threadId?: string;
  runId?: string;
  [key: string]: unknown;
}

export interface RenderGroup {
  count: number;
  total_us: number;
  max_us: number;
}

export interface ClientPerfSample {
  thread_id: string;
  run_id: string;
  trace_id: string;
  browser_span_id: string;
  request_epoch_ms: number;
  duration_ms: number;
  event_count: number;
  sse_first_event_ms?: number;
  first_token_paint_ms?: number;
  jank_count?: number;
  jank_max_ms?: number;
  markdown?: RenderGroup;
  highlight?: RenderGroup;
  timeline?: RenderGroup;
}

export interface ClientPerfBatch {
  schema_version: 1;
  samples: ClientPerfSample[];
}
