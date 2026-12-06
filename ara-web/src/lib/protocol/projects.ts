import { type ReasoningEffort, type PermissionMode, type ThreadStatus, type StatusChip } from './settings';
import { type CommandSpec, type PluginSummary, type PluginLoadError } from './extensions';
import { type ProjectMode } from './context';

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
