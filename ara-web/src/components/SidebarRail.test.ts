import { render } from 'svelte/server';
import { afterEach, describe, expect, it } from 'vitest';
import SidebarRail, { resetSidebarSearchQuery } from './SidebarRail.svelte';

function makeSidebarProps(idPrefix: string) {
  const noop = () => {};
  return {
    projects: [
      {
        id: 'workspace-1',
        name: 'workspace',
        path: '/tmp/ws',
        is_primary: true,
        is_scratch: false,
        git_branch: 'main',
        agent: 'py',
        color: 'blue',
        baseUrl: '',
        workerStatus: 'running' as const,
      },
    ],
    hubEnabled: true,
    activeProjectId: 'workspace-1',
    activeThreadId: 't1',
    projectSessions: {
      'workspace-1': [
        {
          session_id: 't1',
          title: 'First thread',
          model: 'chatgpt:gpt-6-luna',
          created_at: '2026-12-04T08:50:00Z',
          updated_at: '2026-12-04T09:00:00Z',
          message_count: 2,
        },
      ],
    },
    collapsedProjects: {},
    showArchived: false,
    loading: false,
    authRequired: false,
    connectionState: 'connected' as const,
    idPrefix,
    getThreadStatus: () => 'idle' as const,
    isThreadUnread: () => false,
    onQuickWork: noop,
    onNewThreadInProject: noop,
    onSelectThread: noop,
    onRenameSession: noop,
    onTogglePin: noop,
    onToggleArchive: noop,
    onDeleteSession: noop,
    onToggleProject: noop,
    onAddProject: noop,
    onRemoveProject: noop,
    onToggleShowArchived: noop,
    onSearch: noop,
    onOpenSettings: noop,
  };
}

describe('SidebarRail structure and accessibility', () => {
  afterEach(() => {
    resetSidebarSearchQuery();
  });

  it('wraps drawer content in sidebar-body for short-viewport scrolling and tags drawer mode', () => {
    const { body } = render(SidebarRail, { props: makeSidebarProps('mobile') });
    expect(body).toContain('data-drawer-mode="mobile"');
    expect(body).toContain('class="sidebar-body');
    expect(body).toContain('aria-label="Projects and threads"');
  });
});
