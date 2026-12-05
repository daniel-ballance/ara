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
    lifecycleNow: Date.parse('2026-12-04T09:05:00Z'),
    autoSettleDays: 7,
    layout: 'folders' as 'folders' | 'inbox',
    getRunStartedAt: () => null,
    undo: null,
    onSettle: noop,
    onUnsettle: noop,
    onSnooze: noop,
    onWake: noop,
    onMarkUnread: noop,
    onMarkVisited: noop,
    onUndo: noop,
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

  it('sorts threads into pinned, project, snoozed and settled sections with their status', () => {
    const props = makeSidebarProps('desktop');
    const base = props.projectSessions['workspace-1'][0];
    props.projectSessions['workspace-1'] = [
      base,
      { ...base, session_id: 't2', title: 'Pinned thread', pinned: true },
      {
        ...base,
        session_id: 't3',
        title: 'Finished thread',
        last_run_status: 'completed',
        last_run_completed_at: '2026-12-04T09:01:00Z',
      },
      { ...base, session_id: 't4', title: 'Settled thread', settled: true, settled_at: '2026-12-04T09:02:00Z' },
      { ...base, session_id: 't5', title: 'Snoozed thread', snoozed_until: '2026-12-04T10:05:00Z' },
      { ...base, session_id: 't6', title: 'Stale thread', created_at: '2026-11-01T08:00:00Z', updated_at: '2026-11-01T09:00:00Z' },
    ] as typeof props.projectSessions['workspace-1'];
    const { body } = render(SidebarRail, { props });

    const section = (title: string) =>
      new RegExp(`data-section="(\\w+)"[^>]*>(?:(?!</li>)[\\s\\S])*?${title}`).exec(body)?.[1];
    expect(section('First thread')).toBe('active');
    expect(section('Pinned thread')).toBe('pinned');
    expect(section('Finished thread')).toBe('active');
    // Folded shelves list their count but not their rows.
    expect(body).not.toContain('Settled thread');
    expect(body).not.toContain('Snoozed thread');
    expect(body).not.toContain('Stale thread');
    expect(body).toMatch(/Snoozed<\/span>\s*<span class="shelf-count[^"]*">1</);
    expect(body).toMatch(/Settled<\/span>\s*<span class="shelf-count[^"]*">2</);
    expect(body).toMatch(/data-status="done"/);
    expect(body).toContain('Done');
  });

  it('renders the inbox layout flat, with a Working section and a live run timer', () => {
    const props = makeSidebarProps('desktop');
    const base = props.projectSessions['workspace-1'][0];
    props.layout = 'inbox';
    props.projectSessions['workspace-1'] = [base, { ...base, session_id: 't2', title: 'Busy thread' }];
    const { body } = render(SidebarRail, {
      props: {
        ...props,
        getThreadStatus: (_pid: string, sid: string) => (sid === 't2' ? ('running' as const) : ('idle' as const)),
        getRunStartedAt: (_pid: string, sid: string) => (sid === 't2' ? new Date(Date.now() - 65_000).toISOString() : null),
      },
    });
    expect(body).toContain('aria-label="Inbox"');
    expect(body).not.toContain('class="project-section');
    expect(body).toMatch(/data-shelf="working"/);
    expect(body).toMatch(/1m 0\ds/);
  });
});

it('brands the quick action as New chat and suppresses branch metadata for Chat projects', () => {
  const props = makeSidebarProps('desktop');
  const code = props.projects[0];
  const { body } = render(SidebarRail, { props: {
    ...props,
    projects: [
      code,
      { ...code, id: 'meeting', name: 'Meeting', is_primary: false, mode: 'chat', git_branch: 'ancestor-branch' },
    ],
  } });
  expect(body).toContain('>New chat<');
  expect(body).toContain('>Chats<');
  expect(body).toContain('>Meeting<');
  expect(body).not.toContain('ancestor-branch');
  // Code projects render a crisp 2-letter monogram in the folder header.
  expect(body).toContain('>WO<');
});

it('combines New chat and project scope on one strip in multi-project Inbox layout and renders row monograms', () => {
  const props = makeSidebarProps('desktop');
  const code = props.projects[0];
  const second = { ...code, id: 'alpha', name: 'Alpha API', is_primary: false, color: 'emerald' };
  const { body } = render(SidebarRail, {
    props: {
      ...props,
      layout: 'inbox',
      projects: [code, second],
      projectSessions: {
        ...props.projectSessions,
        alpha: [
          {
            ...props.projectSessions['workspace-1'][0],
            session_id: 'a1',
            title: 'Alpha thread',
          },
        ],
      },
    },
  });
  expect(body).toContain('data-split="true"');
  expect(body).toContain('data-color="emerald"');
  expect(body).toContain('>AA<');
});
