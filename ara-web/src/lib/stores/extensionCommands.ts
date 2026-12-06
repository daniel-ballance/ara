import {
  approveWorkspaceTrust, connectMcpServer, fetchExtensions, reconnectAllMcpServers, reloadPlugins,
  revokeWorkspaceTrust, setMcpServerEnabled, setPluginEnabled, UnauthorizedError,
  type AGUIRequestOptions, type ExtensionsMutationResponse,
} from '../agui';
import type {
  CommandSpec, ExtensionsSnapshot, HealthResponse, PluginLoadError, PluginSummary, StatusChip,
} from '../types';

type ToastTone = 'info' | 'warning' | 'error';

export interface ExtensionCommandsState {
  snapshots: Record<string, ExtensionsSnapshot>;
  loading: boolean;
  error: string | null;
  busyKey: string | null;
}

interface ExtensionCommandsPort {
  foregroundProjectId: () => string;
  isAuthBlocked: () => boolean;
  requireAuth: () => void;
  requestOptions: (projectId: string) => AGUIRequestOptions;
  getHealth: (projectId: string) => HealthResponse | undefined;
  setHealth: (projectId: string, health: HealthResponse) => void;
  refreshCustomizations: (projectId: string) => Promise<void>;
  showToast: (message: string, tone: ToastTone) => void;
}

export function mergeExtensionHealth(
  health: HealthResponse,
  data: ExtensionsMutationResponse,
): HealthResponse {
  const { reload, extensions } = data;
  return {
    ...health,
    plugins: Array.isArray(reload?.plugins) ? reload.plugins : health.plugins,
    pluginErrors: Array.isArray(reload?.errors) ? reload.errors : extensions?.pluginErrors ?? health.pluginErrors,
    untrustedWorkspace: typeof reload?.untrusted_workspace === 'boolean'
      ? reload.untrusted_workspace
      : extensions ? !extensions.trusted && extensions.untrustedItems.length > 0 : health.untrustedWorkspace,
    untrustedItems: Array.isArray(reload?.untrusted_items)
      ? reload.untrusted_items : extensions?.untrustedItems ?? health.untrustedItems,
    commands: Array.isArray(data.commands) ? data.commands : health.commands,
    statusChips: Array.isArray(data.statusChips) ? data.statusChips : health.statusChips,
  };
}

export class ExtensionCommands {
  constructor(
    private readonly state: ExtensionCommandsState,
    private readonly port: ExtensionCommandsPort,
  ) {}

  async loadSnapshot(projectId = this.port.foregroundProjectId()): Promise<void> {
    if (this.port.isAuthBlocked()) return;
    this.state.loading = true;
    this.state.error = null;
    try {
      const snapshot = await fetchExtensions(this.port.requestOptions(projectId));
      this.state.snapshots = { ...this.state.snapshots, [projectId]: snapshot };
    } catch (error) {
      if (error instanceof UnauthorizedError) this.port.requireAuth();
      else this.state.error = error instanceof Error ? error.message : String(error);
    } finally {
      this.state.loading = false;
    }
  }

  private async runMutation(
    key: string,
    operation: (options: AGUIRequestOptions, projectId: string) => Promise<void>,
  ): Promise<void> {
    const projectId = this.port.foregroundProjectId();
    this.state.busyKey = key;
    try {
      await operation(this.port.requestOptions(projectId), projectId);
    } catch (error) {
      if (error instanceof UnauthorizedError) this.port.requireAuth();
      else this.port.showToast(error instanceof Error ? error.message : String(error), 'error');
    } finally {
      if (this.state.busyKey === key) this.state.busyKey = null;
    }
  }

  private applyMutation(projectId: string, data: ExtensionsMutationResponse): void {
    if (data.extensions) this.state.snapshots = { ...this.state.snapshots, [projectId]: data.extensions };
    const health = this.port.getHealth(projectId);
    if (health) this.port.setHealth(projectId, mergeExtensionHealth(health, data));
  }

  togglePlugin(name: string, enabled: boolean, scope: 'user' | 'workspace' = 'user') {
    return this.runMutation('plugin:' + name, async (options, projectId) => {
      const data = await setPluginEnabled(options, name, enabled, scope);
      this.applyMutation(projectId, data);
      await this.port.refreshCustomizations(projectId);
      if (data.warning) this.port.showToast(data.warning, 'warning');
      else this.port.showToast((enabled ? 'Enabled' : 'Disabled') + ' plugin ' + name, 'info');
    });
  }

  toggleMcpServer(name: string, enabled: boolean, scope?: 'user' | 'workspace') {
    return this.runMutation('mcp:' + name, async (options, projectId) => {
      const data = await setMcpServerEnabled(options, name, enabled, scope);
      this.applyMutation(projectId, data);
      this.port.showToast((enabled ? 'Enabled' : 'Disabled') + ' MCP server ' + name, 'info');
    });
  }

  connectMcp(name: string, reconnect = false) {
    return this.runMutation('mcp-connect:' + name, async (options, projectId) => {
      const data = await connectMcpServer(options, name, reconnect);
      this.applyMutation(projectId, data);
      if (data.ok) {
        this.port.showToast((reconnect ? 'Reconnected' : 'Connected') + ' MCP server ' + name, 'info');
      } else {
        this.port.showToast(data.error || 'Failed to connect to ' + name, 'error');
      }
    });
  }

  reconnectAllMcp() {
    return this.runMutation('mcp:reconnect-all', async (options, projectId) => {
      const data = await reconnectAllMcpServers(options);
      this.applyMutation(projectId, data);
      this.port.showToast(
        data.ok ? 'Reconnected MCP servers' : 'Some MCP servers failed to reconnect',
        data.ok ? 'info' : 'warning',
      );
    });
  }

  trustWorkspace(scope: 'workspace' | 'mcp' = 'workspace') {
    return this.runMutation('trust', async (options, projectId) => {
      this.applyMutation(projectId, await approveWorkspaceTrust(options, scope));
      await this.port.refreshCustomizations(projectId);
      this.port.showToast(scope === 'mcp' ? 'Approved workspace .mcp.json' : 'Workspace trusted and reloaded', 'info');
    });
  }

  revokeTrust() {
    return this.runMutation('trust', async (options, projectId) => {
      this.applyMutation(projectId, await revokeWorkspaceTrust(options));
      await this.port.refreshCustomizations(projectId);
      this.port.showToast('Revoked workspace trust', 'info');
    });
  }

  reloadPlugins() {
    return this.runMutation('reload', async (options, projectId) => {
      const data = await reloadPlugins(options);
      const health = this.port.getHealth(projectId);
      if (health) {
        this.port.setHealth(projectId, {
          ...health,
          plugins: Array.isArray(data.plugins) ? data.plugins as PluginSummary[] : health.plugins,
          pluginErrors: Array.isArray(data.errors) ? data.errors as PluginLoadError[] : health.pluginErrors,
          untrustedWorkspace: typeof data.untrusted_workspace === 'boolean' ? data.untrusted_workspace : health.untrustedWorkspace,
          untrustedItems: Array.isArray(data.untrusted_items) ? data.untrusted_items as string[] : health.untrustedItems,
          commands: Array.isArray(data.commands) ? data.commands as CommandSpec[] : health.commands,
          statusChips: Array.isArray(data.statusChips) ? data.statusChips as StatusChip[] : health.statusChips,
        });
      }
      if (data.extensions && typeof data.extensions === 'object') {
        this.state.snapshots = { ...this.state.snapshots, [projectId]: data.extensions as ExtensionsSnapshot };
      }
      await this.port.refreshCustomizations(projectId);
      this.port.showToast('Reloaded extensions & customizations', 'info');
    });
  }
}
