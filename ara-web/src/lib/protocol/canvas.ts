import type { A2UIComponentDef } from './surface';
export type A2UIComponent = A2UIComponentDef;

export type SurfacePlacement = 'inline' | 'canvas' | 'removed';

export type TileSize = 'compact' | 'normal' | 'wide';

export type OwnerKind = 'model' | 'extension';

export type RevealHint = 'none' | 'auto' | 'user';

export interface TranscriptAnchor {
  toolCallId?: string | null;
  ordinal: number;
  turnIndex: number;
}

export interface SurfaceInteraction {
  actionId: string;
  label: string;
  status: 'pending' | 'sent' | 'queued' | 'completed' | 'failed' | 'expired';
  at: string;
}

export interface ToolBindingMeta {
  tool: string;
  inputMap?: Record<string, string>;
  resultPath?: string | null;
  errorPath?: string | null;
  loadingPath?: string | null;
  onLoad?: boolean;
  refreshOn?: string[];
  mirror?: 'auto' | 'always' | 'off';
  confirm?: boolean | null;
  confirmMessage?: string | null;
}

export interface ToolConfirmationPayload {
  tool: string;
  server: string;
  title?: string | null;
  args: Record<string, unknown>;
  destructive: boolean;
  trustedTemplate: boolean;
  reason?: string | null;
}

export interface CanvasActivityEvent {
  callId: string;
  threadId: string;
  instanceId: string;
  surfaceId: string;
  pageId: string;
  actionId: string;
  componentId?: string | null;
  actor: 'model' | 'user';
  tool: string;
  phase: 'running' | 'completed' | 'failed';
  argsPreview?: Record<string, unknown>;
  summary?: string | null;
  durationMs?: number | null;
}

export interface A2UISurfacePayload {
  kind: 'a2ui';
  catalogId?: string;
  title?: string | null;
  components: A2UIComponentDef[];
  dataModel?: Record<string, unknown>;
  initialDataModel?: Record<string, unknown>;
  hasHandlers?: boolean;
  toolBindings?: Record<string, ToolBindingMeta>;
  trustedTemplate?: boolean;
  sendDataModel?: boolean;
}

export interface McpAppSurfacePayload {
  kind: 'mcp-app';
  title?: string | null;
  server_name: string;
  resource_uri: string;
  summary_components?: A2UIComponent[];
  descriptor?: Record<string, unknown>;
}

export type SurfacePayload = A2UISurfacePayload | McpAppSurfacePayload;

export interface SurfaceRecord {
  instanceId: string;
  surfaceId: string;
  ownerKind: OwnerKind;
  placement: SurfacePlacement;
  contentRev: number;
  size: TileSize;
  pageId?: string;
  payload: SurfacePayload;
  anchor?: TranscriptAnchor | null;
  extensionName?: string | null;
  stale: boolean;
  lastInteraction?: SurfaceInteraction | null;
  createdAt: string;
  updatedAt: string;
  removedAt?: string | null;
}

export interface CanvasPage {
  id: string;
  title: string;
  order: string[];
}

export interface CanvasLayout {
  order: string[];
  pages?: CanvasPage[];
  layoutRev: number;
  userArranged: boolean;
}

export interface ThreadSurfacesProjection {
  schemaVersion: number;
  threadId: string;
  canvasRev: number;
  layout: CanvasLayout;
  surfaces: SurfaceRecord[];
}

export interface CanvasCommitValue {
  version: number;
  threadId: string;
  canvasRev: number;
  op:
    | 'render'
    | 'update'
    | 'promote'
    | 'arrange'
    | 'reset_layout'
    | 'remove'
    | 'restore'
    | 'stale'
    | 'interaction'
    | 'apply_template'
    | 'pages';
  actor: 'model' | 'extension' | 'user' | 'system';
  revealHint: RevealHint;
  revealPageId?: string | null;
  surface?: SurfaceRecord | null;
  surfaces?: SurfaceRecord[] | null;
  layout: CanvasLayout;
}

export interface CanvasTemplateSummary {
  name: string;
  title: string;
  description: string;
  tags: string[];
  source: 'workspace' | 'user' | 'package';
  packageName?: string | null;
  defaultMode: 'replace' | 'append' | 'new_page';
  pageCount?: number;
  pageIds?: string[];
  tileCount: number;
  tileIds: string[];
  hasInputs: boolean;
  hasHandlers: boolean;
  readyOutOfBox: boolean;
  sourcePath?: string | null;
}

export interface CanvasTemplateLoadError {
  source: string;
  error: string;
}

export interface SaveCanvasTemplateInput {
  name: string;
  title?: string | null;
  description?: string;
  tags?: string[];
  scope?: 'workspace' | 'user';
  tileIds?: string[] | null;
  pageId?: string | null;
  includeData?: boolean;
  defaultMode?: 'replace' | 'append' | 'new_page';
  overwrite?: boolean;
}
