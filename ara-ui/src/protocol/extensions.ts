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

interface PromptSummaryItem {
  name: string;
  description: string;
  source: string;
}

interface InstalledPackageSummary {
  name: string;
  version: string;
  in_overlay: boolean;
  enabled: boolean;
  plugins: string[];
  tui: string[];
  resources: string[];
}

export type McpErrorCode = 'credentials_required' | 'connection_failed' | 'timeout' | 'http_error' | 'tool_discovery_failed' | 'error';

export interface McpServerItem {
  name: string;
  scope: 'user' | 'workspace' | 'runtime';
  transport: 'stdio' | 'http' | 'in_process' | 'unknown';
  target: string;
  enabled: boolean;
  events: string[];
  taskMode: string;
  canToggle: boolean;
  state: 'connected' | 'lazy' | 'error' | 'disabled' | 'credentials_required';
  lastError: string | null;
  errorCode: McpErrorCode | null;
  toolCount: number | null;
  pendingTasks: number;
  headerNames: string[];
  envNames: string[];
  managedSecrets: boolean;
  targetDigest: string | null;
  hasCredentials: boolean;
  hasLiteralCredentials: boolean;
  command?: string;
  args?: string[];
  cwd?: string | null;
  publicEnv?: Record<string, string>;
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
