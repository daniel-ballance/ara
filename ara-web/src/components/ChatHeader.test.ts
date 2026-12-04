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

it('uses singular wording for 1 changed file and aligns Canvas accessible name with visible text', () => {
  const noop = () => {};
  const { body } = render(ChatHeader, { props: {
    title: 'Thread', workspaceName: 'Workspace', gitBranch: 'master', sidebarCollapsed: false,
    changedFileCount: 1, canvasTileCount: 1, stageOpen: true, stageMode: 'split',
    hasMessages: true, hasWorkGroups: true, allWorkExpanded: false, isRunning: false,
    authRequired: false, connectionState: 'connected',
    onOpenMobileDrawer: noop, onToggleDesktopSidebar: noop, onOpenPalette: noop,
    onFork: noop, onToggleFilesDrawer: noop, onToggleStage: noop,
    onToggleAllWork: noop, onOpenSettings: noop,
  } });
  expect(body).toContain('aria-label="1 changed file, toggle drawer"');
  expect(body).not.toContain('1 changed files');
  expect(body).toContain('aria-label="Canvas 1, hide panel"');
});

it('omits keyboard shortcut hints from visible text and accessible names on touch-only devices', () => {
  const noop = () => {};
  const origWindow = globalThis.window;
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      matchMedia: (query: string) => ({
        matches: query.includes('hover: none') && query.includes('pointer: coarse'),
        media: query,
        addEventListener: noop,
        removeEventListener: noop,
      }),
    },
  });
  try {
    const { body } = render(ChatHeader, { props: {
      title: 'Thread', workspaceName: 'Workspace', gitBranch: 'master', sidebarCollapsed: true,
      changedFileCount: 1, canvasTileCount: 1, stageOpen: true, stageMode: 'split',
      hasMessages: true, hasWorkGroups: true, allWorkExpanded: false, isRunning: false,
      authRequired: false, connectionState: 'connected',
      onOpenMobileDrawer: noop, onToggleDesktopSidebar: noop, onOpenPalette: noop,
      onFork: noop, onToggleFilesDrawer: noop, onToggleStage: noop,
      onToggleAllWork: noop, onOpenSettings: noop,
    } });
    expect(body).toContain('aria-label="Open command palette"');
    expect(body).not.toContain('⌘K');
    expect(body).not.toContain('⌘B');
    expect(body).not.toContain('⌘.');
    expect(body).not.toContain('⌘,');
  } finally {
    Object.defineProperty(globalThis, 'window', { configurable: true, value: origWindow });
  }
});
