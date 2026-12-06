import type { SidebarLayout } from '../../lib/threadLifecycle';
import type {
  CustomThemeMeta,
  ExtensionPluginItem,
  ExtensionsSnapshot,
  PermissionMode,
  PluginLoadError,
  PluginSummary,
  PresetChoice,
  SettingsTabId,
  ThemeChoice,
  WebAssetMeta,
} from '../../lib/types';
export interface SettingsProps {
  open: boolean;
  initialTab?: SettingsTabId;
  authToken: string;
  authRequired: boolean;
  /** Opt-in: keep a copy of the token in localStorage so it survives an installed-app relaunch. */
  rememberToken?: boolean;
  theme: ThemeChoice;
  preset: PresetChoice;
  customThemes?: CustomThemeMeta[];
  customizationStyles?: WebAssetMeta[];
  customizationScripts?: WebAssetMeta[];
  customizationErrors?: Array<{ source: string; error: string }>;
  permissionMode: PermissionMode | string;
  workspaceName?: string | null;
  plugins: PluginSummary[];
  pluginErrors?: PluginLoadError[];
  untrustedItems?: string[];
  extensionsSnapshot?: ExtensionsSnapshot | null;
  extensionsLoading?: boolean;
  extensionsError?: string | null;
  extensionsBusyKey?: string | null;
  onClose: () => void;
  onSaveToken: (token: string, remember: boolean) => void;
  onThemeChange: (theme: ThemeChoice) => void;
  onPresetChange: (preset: PresetChoice) => void;
  onPermissionModeChange?: (mode: PermissionMode) => void;
  onReloadPlugins: () => void;
  onRefreshExtensions?: () => void;
  onTogglePlugin?: (name: string, enabled: boolean, scope: 'user' | 'workspace') => void;
  onToggleMcpServer?: (name: string, enabled: boolean, scope?: 'user' | 'workspace') => void;
  onConnectMcpServer?: (name: string, reconnect: boolean) => void;
  onReconnectAllMcp?: () => void;
  onTrustWorkspace?: (scope: 'workspace' | 'mcp') => void;
  onRevokeTrust?: () => void;
  /** Idle threads settle after this many days; `null` = never. */
  autoSettleDays?: number | null;
  sidebarLayout?: SidebarLayout;
  onSidebarLayoutChange?: (layout: SidebarLayout) => void;
  onAutoSettleChange?: (days: number | null) => void;
}
