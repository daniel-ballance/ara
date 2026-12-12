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

it('shows drawer badges in priority order (attention > unread > running) and omits them when zero', () => {
  const noop = () => {};
  const base = {
    title: 'Thread', workspaceName: 'Workspace', gitBranch: null, sidebarCollapsed: true,
    changedFileCount: 0, hasMessages: true, hasWorkGroups: false,
    allWorkExpanded: false, isRunning: true, authRequired: false, connectionState: 'running' as const,
    onOpenMobileDrawer: noop, onToggleDesktopSidebar: noop, onOpenPalette: noop,
    onFork: noop, onToggleFilesDrawer: noop, onToggleAllWork: noop, onOpenSettings: noop,
  };

  // Active thread is running (isRunning: true), but no OTHER threads in the drawer -> no badge.
  const empty = render(ChatHeader, { props: { ...base, attentionCount: 0, unreadCount: 0, runningCount: 0 } }).body;
  expect(empty).not.toContain('btn-badge');
  expect(empty).toContain('aria-label="Open projects and threads"');
  expect(empty).toContain('aria-label="WO, Expand sidebar"');

  // Unread beats running when no thread awaits input.
  const unread = render(ChatHeader, { props: { ...base, attentionCount: 0, unreadCount: 2, runningCount: 3 } }).body;
  expect(unread).toMatch(/<span class="btn-badge unread[^"]*">2<\/span>/);
  expect(unread).not.toContain('btn-badge running');
  expect(unread).toContain('aria-label="Open projects and threads, 2 unread"');
  expect(unread).toContain('aria-label="WO 2 unread, Expand sidebar"');

  // Running shows when only background runs exist.
  const running = render(ChatHeader, { props: { ...base, attentionCount: 0, unreadCount: 0, runningCount: 1 } }).body;
  expect(running).toMatch(/<span class="btn-badge running[^"]*">1<\/span>/);
  expect(running).toContain('aria-label="Open projects and threads, 1 running"');
  expect(running).toContain('aria-label="WO 1 running, Expand sidebar"');
});

it('shows Chats, the active agent, and context without an ancestor Git branch', () => {
  const noop = () => {};
  const { body } = render(ChatHeader, { props: {
    title: 'Conversation', workspaceName: 'Chats', gitBranch: 'ancestor-branch',
    projectMode: 'chat', isScratch: true, agentName: 'review', contextCount: 2, contextOpen: true,
    sidebarCollapsed: false, changedFileCount: 1, hasMessages: true, hasWorkGroups: false,
    allWorkExpanded: false, isRunning: false, authRequired: false, connectionState: 'connected',
    onOpenMobileDrawer: noop, onToggleDesktopSidebar: noop, onOpenPalette: noop,
    onFork: noop, onToggleFilesDrawer: noop, onToggleContext: noop, onToggleAllWork: noop,
    onOpenSettings: noop,
  } });
  expect(body).toContain('>Chats<');
  expect(body).toContain('>review<');
  expect(body).toContain('aria-label="Toggle project context" aria-expanded="true"');
  expect(body).not.toContain('ancestor-branch');
  expect(body).toContain('1 changed file, toggle drawer');
});

it('renders a semantic desktop breadcrumb with workspace monogram and current thread page', () => {
  const noop = () => {};
  const { body } = render(ChatHeader, { props: {
    title: 'Fix auth redirect', workspaceName: 'Ara Core', workspaceColor: 'emerald',
    gitBranch: 'main', sidebarCollapsed: false, hasMessages: true, hasWorkGroups: false,
    allWorkExpanded: false, isRunning: false, authRequired: false, connectionState: 'connected',
    onOpenMobileDrawer: noop, onToggleDesktopSidebar: noop, onOpenPalette: noop,
    onFork: noop, onToggleAllWork: noop, onOpenSettings: noop,
  } });
  expect(body).toContain('aria-label="Breadcrumb"');
  expect(body).toContain('aria-current="page"');
  expect(body).toContain('data-color="emerald"');
  expect(body).toContain('>AC<');
  expect(body).toContain('>Ara Core<');
  expect(body).toContain('>Fix auth redirect<');
});

it('provides one reversible Canvas action in tab mode without repeating healthy status', () => {
  const noop = () => {};
  for (const stageMobileTab of ['chat', 'canvas'] as const) {
    const { body } = render(ChatHeader, { props: {
      title: 'Thread', workspaceName: 'Design', gitBranch: null, sidebarCollapsed: false,
      canvasTileCount: 2, canvasUnreadCount: 1, stageMode: 'tabs', stageMobileTab,
      hasMessages: false, hasWorkGroups: false, allWorkExpanded: false, isRunning: false,
      authRequired: false, connectionState: 'connected', onOpenMobileDrawer: noop,
      onToggleDesktopSidebar: noop, onOpenPalette: noop, onFork: noop, onSelectStageTab: noop,
      onToggleAllWork: noop, onOpenSettings: noop,
    } });
    expect(body).not.toContain('mobile-dot');
    expect(body).not.toContain('role="tablist"');
    expect(body).toContain(stageMobileTab === 'chat' ? 'Show Canvas, 2 tiles, 1 unread' : 'Back to chat');
  }
});
