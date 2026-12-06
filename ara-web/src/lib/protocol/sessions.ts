import { type ReasoningEffort, type PermissionMode, type ThreadStatus } from './settings';
import { type AskUserPrompt, type AGUIEvent } from './events';
import { type ThreadSurfacesProjection } from './canvas';

export interface SessionSummary {
  thread_workspace_dir?: string | null;
  recovery_notice?: string | null;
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
  pinned?: boolean;
  archived?: boolean;
  /** Thread lifecycle (see `lib/threadLifecycle.ts`). */
  settled?: boolean;
  settled_at?: string | null;
  unsettled_at?: string | null;
  snoozed_until?: string | null;
  last_visited_at?: string | null;
  last_run_status?: 'completed' | 'failed' | 'cancelled' | null;
  last_run_completed_at?: string | null;
  parent_session_id?: string | null;
  parent_turn_index?: number | null;
  project_id?: string | null;
  worktree_path?: string | null;
  branch?: string | null;
}

export interface InputContentDataSource {
  type: 'data';
  value: string;
  mimeType: string;
}

export interface InputContentUrlSource {
  type: 'url';
  value: string;
  mimeType?: string | null;
}

export type UserContentPart =
  | { type: 'text'; text: string; metadata?: Record<string, unknown> }
  | {
      type: 'image' | 'audio' | 'video' | 'document';
      source: InputContentDataSource | InputContentUrlSource;
      metadata?: Record<string, unknown>;
    };

export interface UserAttachmentPreview {
  kind: 'image' | 'audio' | 'video' | 'document';
  name: string;
  mimeType: string;
  dataUrl?: string;
  sizeBytes?: number;
}

export interface QueuedPrompt {
  id: string;
  text: string;
  kind: 'steer' | 'followUp';
  attachments: string[];
  content?: UserContentPart[] | null;
  created_at: number;
}

export interface ThreadSnapshotResponse {
  runtimeId?: string | null;
  threadId: string;
  status: ThreadStatus;
  activeRunId?: string | null;
  lastSeq: number;
  summary: SessionSummary | null;
  snapshot: AGUIEvent;
  surfaces?: ThreadSurfacesProjection | null;
  liveEvents: AGUIEvent[];
  pendingInterrupts: Array<Record<string, unknown>>;
  pendingAskUser: AskUserPrompt | null;
  queue: QueuedPrompt[];
  model?: string | null;
  modelDisplayName?: string | null;
  reasoningEffort?: ReasoningEffort | null;
  permissionMode?: PermissionMode;
  contextWindow?: number | null;
  worktreePath?: string | null;
  branch?: string | null;
}
