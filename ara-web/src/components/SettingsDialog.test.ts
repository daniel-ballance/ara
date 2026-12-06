import { render } from 'svelte/server';
import { describe, expect, it } from 'vitest';
import type { ExtensionsSnapshot } from '../lib/types';
import SettingsDialog from './SettingsDialog.svelte';

function makeSnapshot(overrides?: Partial<ExtensionsSnapshot>): ExtensionsSnapshot {
  return {
    workspaceName: 'ara',
    workspaceDir: '/tmp/ara',
    trusted: false,
    mcpTrusted: false,
    untrustedItems: ['.ara/plugins/custom.py', '.mcp.json'],
    plugins: [
      {
        name: 'ara',
        description: 'Core Ara management commands',
        source: 'builtin',
        sourceLabel: 'builtin:ara',
        enabled: true,
        configurable: false,
        workspaceOverride: null,
        commands: ['/plugins', '/perf', '/trust'],
        actions: ['trust'],
        capabilityCount: 0,
        hasStatusChips: false,
      },
      {
        name: 'hello',
        description: 'Greeting extension',
        source: 'user',
        sourceLabel: '/home/u/.ara/plugins/hello.py',
        enabled: false,
        configurable: true,
        workspaceOverride: null,
        commands: [],
        actions: [],
        capabilityCount: 1,
        hasStatusChips: false,
      },
    ],
    pluginErrors: [{ source: 'broken.py', error: 'SyntaxError: invalid syntax' }],
    prompts: [{ name: 'review', description: 'Review diff', source: 'workspace' }],
    packages: [
      {
        name: 'ara-demo-pkg',
        version: '0.2.0',
        in_overlay: true,
        enabled: true,
        plugins: ['demo'],
        tui: [],
        resources: ['themes'],
      },
    ],
    mcp: {
      pluginEnabled: true,
      untrustedProjectFile: true,
      servers: [
        {
          name: 'workbench',
          scope: 'user',
          transport: 'stdio',
          target: 'uv run ara-mcp-workbench',
          enabled: true,
          events: ['job.done'],
          taskMode: 'fire_and_wake',
          canToggle: true,
          state: 'connected',
          lastError: null,
          errorCode: null,
          toolCount: 1,
          pendingTasks: 1,
          headerNames: [],
          envNames: [],
          managedSecrets: false,
          targetDigest: null,
          hasCredentials: false,
          hasLiteralCredentials: false,
        },
      ],
      recentEvents: [],
    },
    ...overrides,
  };
}

function makeProps(overrides?: Record<string, unknown>) {
  const noop = () => {};
  return {
    open: true,
    authToken: '',
    authRequired: false,
    theme: 'dark' as const,
    preset: 't3-slate',
    customThemes: [],
    customizationStyles: [{ id: 's1', name: 'polish.css', source: 'user', url: '/ext/s1' }],
    customizationScripts: [],
    customizationErrors: [],
    permissionMode: 'auto' as const,
    workspaceName: 'ara',
    plugins: [],
    pluginErrors: [],
    untrustedItems: [],
    extensionsSnapshot: makeSnapshot(),
    onClose: noop,
    onSaveToken: noop,
    onThemeChange: noop,
    onPresetChange: noop,
    onPermissionModeChange: noop,
    onReloadPlugins: noop,
    onTogglePlugin: noop,
    onToggleMcpServer: noop,
    onConnectMcpServer: noop,
    onReconnectAllMcp: noop,
    onTrustWorkspace: noop,
    onRevokeTrust: noop,
    onSidebarLayoutChange: noop,
    onAutoSettleChange: noop,
    ...overrides,
  };
}

describe('SettingsDialog', () => {
  it('uses unified Settings title and renders accessible tabs for General, Appearance, Plugins, and MCP', () => {
    const { body } = render(SettingsDialog, { props: makeProps() });
    expect(body).toMatch(/id="settings-dialog-title"[^>]*>Settings<\/h2>/);
    expect(body).not.toContain('Settings &amp; appearance');
    expect(body).toContain('role="tablist"');
    expect(body).toContain('id="settings-tab-general"');
    expect(body).toContain('id="settings-tab-appearance"');
    expect(body).toContain('id="settings-tab-plugins"');
    expect(body).toContain('id="settings-tab-mcp"');
    expect(body).toContain('aria-selected="true"');
  });

  it('renders interactive permission policy controls in General and customizations in Appearance', () => {
    const { body } = render(SettingsDialog, { props: makeProps({ initialTab: 'general' }) });
    expect(body).toContain('name="ara-permission-mode"');
    expect(body).toContain('Full access');
    expect(body).toContain('polish.css');
  });

  it('renders plugin toggles, workspace trust, errors, prompts, packages, and MCP controls', () => {
    const { body } = render(SettingsDialog, { props: makeProps({ initialTab: 'plugins' }) });
    expect(body).toContain('Trust workspace');
    expect(body).toContain('.ara/plugins/custom.py');
    expect(body).toContain('role="switch"');
    expect(body).toContain('Enable hello');
    expect(body).toContain('SyntaxError: invalid syntax');
    expect(body).toContain('/review');
    expect(body).toContain('ara-demo-pkg');
    expect(body).toContain('workbench');
    expect(body).toContain('uv run ara-mcp-workbench');
    expect(body).toContain('Trust .mcp.json');
    expect(body).toContain('Reconnect all');
  });
});
