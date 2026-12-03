import { render } from 'svelte/server';
import { expect, it } from 'vitest';
import ChatHeader from './ChatHeader.svelte';

it('includes the visible shortcut and counts in header button names', () => {
  const noop = () => {};
  const { body } = render(ChatHeader, { props: {
    title: 'Thread', workspaceName: 'Workspace', gitBranch: null, sidebarCollapsed: true,
    attentionCount: 2, changedFileCount: 3, hasMessages: true, hasWorkGroups: true,
    allWorkExpanded: false, isRunning: true, authRequired: false, connectionState: 'running',
    onOpenMobileDrawer: noop, onToggleDesktopSidebar: noop, onOpenPalette: noop,
    onFork: noop, onToggleFilesDrawer: noop, onToggleAllWork: noop, onOpenSettings: noop,
  } });
  expect(body).toContain('aria-label="WO 2 awaiting input, Expand sidebar"');
  expect(body).toContain('aria-label="⌘K Open command palette"');
  expect(body).toContain('aria-label="3 changed files, toggle drawer"');
  expect(body).toContain('aria-label="Open projects and threads, 2 awaiting input"');
});
