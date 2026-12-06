import type { A2UIActionMessage } from '@ara/ui/a2ui';
import type { ToolConfirmationPayload } from '@ara/ui/protocol/canvas';
import type { MountedTile } from './surfaces';

export type LayoutMode = 'dashboard' | 'master-detail';
export type AutonomyMode = 'observe' | 'assist';

export interface ModuleTemplateSummary {
  name: string;
  title: string;
  description: string;
  kind?: string;
  tags?: string[];
}

export interface AuditEntryRecord {
  seq: number;
  timestamp: string;
  callId: string;
  phase: 'intent' | 'completed' | 'failed' | 'blocked' | 'cancelled';
  scopeId: string;
  viewId?: string;
  actor?: string;
  server?: string;
  tool: string;
  autonomyMode?: string;
  confirmed?: boolean;
  planDigest?: string;
  summary?: string;
  error?: string;
  durationMs?: number;
}

export interface LogBufferState {
  lines: Array<{ seq: number; timestamp?: string; level?: string; message: string; taskId?: string }>;
  gap: { skippedFrom: number; skippedTo: number; missedCount: number } | null;
  latestSeq: number;
}

export interface PendingModuleConfirmation {
  tile: MountedTile;
  msg: A2UIActionMessage;
  confirmation: ToolConfirmationPayload;
}

export interface StatusNotice {
  tone: 'info' | 'ok' | 'warn' | 'err';
  text: string;
  action?: { label: string; run: () => void };
}

export interface RecentChat {
  session_id: string;
  title?: string | null;
}

export interface SaveModuleInput {
  name: string;
  title: string;
  description: string;
  liveModule: boolean;
  snapshot: boolean;
  includeData: boolean;
  operatorReviewed: boolean;
  overwrite?: boolean;
}

export interface SurfaceActionResponse {
  ok?: boolean;
  code?: string;
  detail?: string;
  message?: string;
  confirmation?: ToolConfirmationPayload;
}
