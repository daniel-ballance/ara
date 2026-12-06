export type StatusTone = 'muted' | 'info' | 'accent' | 'success' | 'warning' | 'error';

export type ThemeChoice = 'system' | 'light' | 'dark';
export type PresetChoice = string;
export type ReasoningEffort = 'none' | 'minimal' | 'low' | 'medium' | 'high' | 'xhigh' | 'max';
export type PermissionMode = 'auto' | 'full' | 'read-only';
export type ThreadStatus = 'idle' | 'running' | 'needs_approval' | 'needs_answer' | 'error';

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
  description?: string;
  source?: string | null;
  commands?: string[];
  capability_count?: number;
  has_status_chips?: boolean;
  actions?: string[];
}

export interface PluginLoadError {
  source: string;
  error: string;
}

export interface CustomThemeMeta {
  id: string;
  label: string;
  dark: boolean;
  modes?: Array<'light' | 'dark'>;
  source: string;
  seeds: Record<string, string>;
  css: string;
}

export interface WebAssetMeta {
  id: string;
  name: string;
  source: string;
  url: string;
}

export interface CustomizationsManifest {
  revision: string;
  themes: CustomThemeMeta[];
  styles: WebAssetMeta[];
  scripts: WebAssetMeta[];
  untrusted: string[];
}

export type SettingsTabId = 'general' | 'appearance' | 'plugins' | 'mcp';

export interface ExtensionPluginItem {
  name: string;
  description: string;
  source: 'builtin' | 'workspace' | 'user' | 'package' | string;
  sourceLabel: string;
  enabled: boolean;
  configurable: boolean;
  workspaceOverride: boolean | null;
  commands: string[];
  actions: string[];
  capabilityCount: number;
  hasStatusChips: boolean;
}

export interface PromptSummaryItem {
  name: string;
  description: string;
  source: string;
}

export interface InstalledPackageSummary {
  name: string;
  version: string;
  in_overlay: boolean;
  enabled: boolean;
  plugins: string[];
  tui: string[];
  resources: string[];
}

export interface McpServerItem {
  name: string;
  scope: 'user' | 'workspace' | 'runtime';
  transport: 'stdio' | 'http' | 'in_process' | 'unknown';
  target: string;
  enabled: boolean;
  events: string[];
  taskMode: string;
  canToggle: boolean;
  state: 'connected' | 'lazy' | 'error' | 'disabled';
  lastError: string | null;
  pendingTasks: number;
}

export interface McpRecentEvent {
  server: string;
  eventName: string;
  eventId: string;
}

export interface ExtensionsSnapshot {
  workspaceName: string;
  workspaceDir: string;
  trusted: boolean;
  mcpTrusted: boolean;
  untrustedItems: string[];
  plugins: ExtensionPluginItem[];
  pluginErrors: PluginLoadError[];
  prompts: PromptSummaryItem[];
  packages: InstalledPackageSummary[];
  mcp: {
    pluginEnabled: boolean;
    untrustedProjectFile: boolean;
    servers: McpServerItem[];
    recentEvents: McpRecentEvent[];
  };
}

export interface ProjectInfo {
  mode?: ProjectMode;
  is_managed_dir?: boolean;
  id: string;
  name: string;
  path: string;
  agent: string;
  is_scratch: boolean;
  is_primary: boolean;
  color: string;
  git_branch?: string | null;
  baseUrl: string;
  workerStatus: 'in-process' | 'running' | 'stopped';
  added_at?: number;
  last_opened_at?: number;
}

export interface HealthResponse {
  projectMode?: ProjectMode;
  runtimeId?: string | null;
  workerStatus?: ProjectInfo["workerStatus"];
  isScratch?: boolean;
  turnTraceContext?: boolean;
  clientPerfVersion?: number;
  status: string;
  threadId: string;
  model: string;
  modelDisplayName?: string | null;
  reasoningEffort?: ReasoningEffort | null;
  contextWindow: number | null;
  permissionMode: PermissionMode;
  activeThreads?: string[];
  threadStatuses?: Record<string, ThreadStatus>;
  /** ISO start time of the run each working thread is executing. */
  threadRunStartedAt?: Record<string, string>;
  lastSeq?: number;
  workspaceName?: string | null;
  workspaceDir?: string | null;
  agentName?: string | null;
  gitBranch?: string | null;
  plugins: PluginSummary[];
  pluginErrors?: PluginLoadError[];
  untrustedWorkspace?: boolean;
  webLayout?: 'chat-first' | 'canvas-first';
  defaultCanvas?: string | null;
  followAgent?: boolean;
  copilotDock?: 'right' | 'collapsed';
  untrustedItems?: string[];
  commands: CommandSpec[];
  statusChips: StatusChip[];
  hubEnabled?: boolean;
  multimodalInput?: boolean;
  primaryProjectId?: string;
  projects?: ProjectInfo[];
}

export interface ModelChoice {
  model_ref: string;
  provider: string;
  source?: string | null;
  context_window?: number | null;
  display_name?: string | null;
}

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

export interface DirectoryEntry {
  name: string;
  path: string;
  isGit: boolean;
}

export interface DirectoryListing {
  path: string;
  parent: string | null;
  isGit: boolean;
  entries: DirectoryEntry[];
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
  approval_tool?: string;
  request_id: string;
  questions: AskUserQuestion[];
}

import type {
  A2UIComponentDef,
  A2UISurfaceState,
} from './a2ui';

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
  content?: string | UserContentPart[] | null;
  toolCalls?: WireToolCall[];
  toolCallId?: string;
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

export type ProjectMode = 'code' | 'chat';

export interface AddProjectInput {
  path?: string;
  name?: string;
  mode?: ProjectMode;
  agent?: string;
  create_dir?: boolean;
  git_init?: boolean;
}

export interface AgentChoice {
  name: string;
  description: string;
  source: string;
  readOnly: boolean;
}

export interface ContextFileEntry {
  name: string;
  sizeBytes: number;
  modifiedAt: string;
  mimeType: string;
  previewKind: 'markdown' | 'text' | 'code' | 'image' | 'download';
}

export interface ContextSnapshot {
  mode: 'chat';
  scope: 'project' | 'chat' | 'legacy_scratch';
  instructions: string;
  instructionsRevision: string;
  uploads: ContextFileEntry[];
  artifacts: ContextFileEntry[];
}
