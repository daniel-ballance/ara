import { render } from 'svelte/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import CommandPalette from './CommandPalette.svelte';

function makePaletteProps() {
  const noop = () => {};
  return {
    open: true,
    hubEnabled: true,
    projects: [],
    projectSessions: {},
    activeProjectId: 'p1',
    attentionThreads: [],
    runningThreads: [],
    models: [],
    activeModel: 'chatgpt:gpt-6-luna',
    activeModelDisplayName: 'GPT-6 Luna (ChatGPT)',
    reasoningEffort: 'high' as const,
    permissionMode: 'auto' as const,
    commands: [],
    sidebarCollapsed: false,
    filesDrawerOpen: false,
    allWorkExpanded: false,
    hasMessages: false,
    isRunning: false,
    onClose: noop,
    onQuickWork: noop,
    onNewSession: noop,
    onNewThreadInProject: noop,
    onAddProject: noop,
    onForkSession: noop,
    onCompactThread: noop,
    onExportThread: noop,
    onIsolateWorktree: noop,
    onToggleFilesDrawer: noop,
    onSelectSession: noop,
    onSelectModel: noop,
    onSetReasoningEffort: noop,
    onSetPermissionMode: noop,
    onRunCommand: noop,
    onToggleSidebar: noop,
    onToggleAllWork: noop,
    onSetTheme: noop,
    onSetPreset: noop,
    onOpenSettings: noop,
    onOpenModelDialog: noop,
  };
}

describe('CommandPalette shortcuts and touch-only presentation', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('does not advertise ⌘↵ as a global shortcut on Quick work or in the placeholder', () => {
    const { body } = render(CommandPalette, { props: makePaletteProps() });
    expect(body).not.toContain('⌘↵');
    expect(body).toContain('placeholder="Search actions, !attention, #threads, @models…"');
  });

  it('uses the concise placeholder on touch-only devices even on tablet widths', () => {
    vi.stubGlobal('window', {
      matchMedia: (query: string) => ({
        matches: query.includes('hover: none') && query.includes('pointer: coarse'),
        media: query,
        addEventListener: () => {},
        removeEventListener: () => {},
      }),
    });
    const { body } = render(CommandPalette, { props: makePaletteProps() });
    expect(body).toContain('placeholder="Search actions, threads…"');
  });
});
