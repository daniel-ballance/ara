import { describe, expect, it } from 'vitest';
import {
  buildSidebarModel,
  compactAge,
  hasUnseenCompletion,
  inboxOrder,
  nextLifecycleDeadline,
  nextThreadKey,
  parseCustomSnooze,
  resolveRowStatus,
  snoozeOptions,
  snoozeRemaining,
  summarizeDrawerActivity,
  threadSection,
  toLocalInputValue,
  wokeAt,
  workingDuration,
} from './threadLifecycle';
import type { SessionSummary } from './types';

const NOW = Date.parse('2026-12-04T12:00:00Z');
const ago = (ms: number) => new Date(NOW - ms).toISOString();
const MIN = 60_000;
const HOUR = 60 * MIN;
const DAY = 24 * HOUR;

function thread(over: Partial<SessionSummary> = {}): SessionSummary {
  return {
    session_id: 't',
    title: 'Thread',
    model: 'm',
    created_at: ago(2 * HOUR),
    updated_at: ago(HOUR),
    message_count: 2,
    ...over,
  };
}

describe('unread', () => {
  it('is a completed or failed run the user has not opened since', () => {
    const done = { last_run_status: 'completed' as const, last_run_completed_at: ago(10 * MIN) };
    expect(hasUnseenCompletion(thread(done))).toBe(true);
    expect(hasUnseenCompletion(thread({ ...done, last_visited_at: ago(5 * MIN) }))).toBe(false);
    expect(hasUnseenCompletion(thread({ ...done, last_visited_at: ago(20 * MIN) }))).toBe(true);
    expect(hasUnseenCompletion(thread({ ...done, last_run_status: 'failed' }))).toBe(true);
  });

  it('never counts a stopped run or a thread with no run', () => {
    expect(hasUnseenCompletion(thread())).toBe(false);
    expect(
      hasUnseenCompletion(thread({ last_run_status: 'cancelled', last_run_completed_at: ago(MIN) })),
    ).toBe(false);
  });
});

describe('sections', () => {
  it('places a thread by snooze, then settle, then pin', () => {
    const later = new Date(NOW + HOUR).toISOString();
    expect(threadSection(thread(), 'idle', NOW, 7)).toBe('active');
    expect(threadSection(thread({ pinned: true }), 'idle', NOW, 7)).toBe('pinned');
    expect(threadSection(thread({ settled: true, pinned: true }), 'idle', NOW, 7)).toBe('settled');
    expect(threadSection(thread({ snoozed_until: later, pinned: true }), 'idle', NOW, 7)).toBe('snoozed');
    expect(threadSection(thread({ snoozed_until: ago(MIN) }), 'idle', NOW, 7)).toBe('active');
  });

  it('keeps a thread that is working or needs the user in view whatever was set', () => {
    const later = new Date(NOW + HOUR).toISOString();
    for (const live of ['running', 'needs_approval', 'needs_answer', 'error'] as const) {
      expect(threadSection(thread({ settled: true }), live, NOW, 7)).toBe('active');
      expect(threadSection(thread({ snoozed_until: later }), live, NOW, 7)).toBe('active');
    }
  });

  it('lets a failure the user has seen, or has settled, leave the inbox', () => {
    const failed = { last_run_status: 'failed' as const, last_run_completed_at: ago(HOUR) };
    expect(threadSection(thread({ ...failed, settled: true }), 'error', NOW, 7)).toBe('active');
    expect(threadSection(thread({ ...failed, settled: true, last_visited_at: ago(MIN) }), 'error', NOW, 7)).toBe(
      'settled',
    );
  });

  it('settles idle threads after the inactivity window, unless pinned, unread or switched off', () => {
    const stale = { created_at: ago(30 * DAY), updated_at: ago(8 * DAY) };
    expect(threadSection(thread(stale), 'idle', NOW, 7)).toBe('settled');
    expect(threadSection(thread(stale), 'idle', NOW, 14)).toBe('active');
    expect(threadSection(thread(stale), 'idle', NOW, null)).toBe('active');
    expect(threadSection(thread({ ...stale, pinned: true }), 'idle', NOW, 7)).toBe('pinned');
    expect(threadSection(thread({ ...stale, unsettled_at: ago(HOUR) }), 'idle', NOW, 7)).toBe('active');
    expect(
      threadSection(
        thread({ ...stale, last_run_status: 'completed', last_run_completed_at: ago(8 * DAY) }),
        'idle',
        NOW,
        7,
      ),
    ).toBe('active');
  });
});

describe('row status', () => {
  const done = { last_run_status: 'completed' as const, last_run_completed_at: ago(10 * MIN) };

  it('follows the precedence approval, input, working, failed, woke, done', () => {
    const everything = thread({ ...done, snoozed_until: ago(MIN) });
    expect(resolveRowStatus(everything, 'needs_approval', NOW)?.kind).toBe('approval');
    expect(resolveRowStatus(everything, 'needs_answer', NOW)?.kind).toBe('input');
    expect(resolveRowStatus(everything, 'running', NOW)?.kind).toBe('working');
    expect(resolveRowStatus(thread({ ...done, last_run_status: 'failed' }), 'error', NOW)?.kind).toBe('failed');
    expect(resolveRowStatus(everything, 'idle', NOW)?.kind).toBe('woke');
    expect(resolveRowStatus(thread(done), 'idle', NOW)?.kind).toBe('done');
    expect(resolveRowStatus(thread(), 'idle', NOW)).toBeNull();
  });

  it('drops Done, Failed and Woke once the thread has been opened', () => {
    const seen = { last_visited_at: ago(MIN) };
    expect(resolveRowStatus(thread({ ...done, ...seen }), 'idle', NOW)).toBeNull();
    expect(resolveRowStatus(thread({ ...done, ...seen, last_run_status: 'failed' }), 'error', NOW)).toBeNull();
    expect(wokeAt(thread({ snoozed_until: ago(5 * MIN), ...seen }), NOW)).toBeNull();
    expect(wokeAt(thread({ snoozed_until: ago(5 * MIN), last_visited_at: ago(HOUR) }), NOW)).not.toBeNull();
  });
});

describe('time labels', () => {
  it('formats ages and remaining snooze compactly', () => {
    expect(compactAge(ago(20_000), NOW)).toBe('now');
    expect(compactAge(ago(5 * MIN), NOW)).toBe('5m');
    expect(compactAge(ago(3 * HOUR), NOW)).toBe('3h');
    expect(compactAge(ago(2 * DAY), NOW)).toBe('2d');
    expect(snoozeRemaining(new Date(NOW + 45 * MIN).toISOString(), NOW)).toBe('45m');
    expect(snoozeRemaining(new Date(NOW + 90 * MIN).toISOString(), NOW)).toBe('2h');
    expect(snoozeRemaining(new Date(NOW + 3 * DAY).toISOString(), NOW)).toBe('3d');
    expect(snoozeRemaining(ago(MIN), NOW)).toBe('now');
  });

  it('offers only future, distinct snooze times in order', () => {
    // A local Friday at 17:30: "in 1 hour" lands after "this evening".
    const now = new Date(2026, 11, 4, 17, 30, 0);
    const opts = snoozeOptions(now);
    expect(opts.map((o) => o.id)).toEqual(['at:today:18', 'after:60', 'after:180', 'at:tomorrow:9', 'at:monday:9']);
    expect(opts.every((o) => Date.parse(o.until) > now.getTime())).toBe(true);
    expect(new Date(opts[4].until).getDay()).toBe(1);

    // Late evening: "this evening" has passed and is dropped.
    expect(snoozeOptions(new Date(2026, 11, 4, 21, 0, 0)).map((o) => o.id)).not.toContain('at:today:18');
  });

  it('formats how long a run has been working', () => {
    expect(workingDuration(ago(8_400), NOW)).toBe('8s');
    expect(workingDuration(ago(3 * MIN + 5_000), NOW)).toBe('3m 05s');
    expect(workingDuration(ago(HOUR + 12 * MIN), NOW)).toBe('1h 12m');
    expect(workingDuration(null, NOW)).toBe('');
  });

  it('accepts a custom snooze time only when it is valid and in the future', () => {
    const now = new Date(2026, 11, 4, 17, 30, 0);
    const later = toLocalInputValue(new Date(2026, 11, 5, 8, 15, 0));
    expect(later).toBe('2026-12-05T08:15');
    expect(parseCustomSnooze(later, now.getTime())).toBe(new Date(2026, 11, 5, 8, 15, 0).toISOString());
    expect(parseCustomSnooze(toLocalInputValue(now), now.getTime())).toBeNull();
    expect(parseCustomSnooze('', now.getTime())).toBeNull();
    expect(parseCustomSnooze('tomorrow', now.getTime())).toBeNull();
  });

  it('finds the next snooze to end', () => {
    const soon = new Date(NOW + 10 * MIN).toISOString();
    const later = new Date(NOW + HOUR).toISOString();
    expect(nextLifecycleDeadline([thread({ snoozed_until: later }), thread({ snoozed_until: soon })], NOW)).toBe(
      Date.parse(soon),
    );
    expect(nextLifecycleDeadline([thread({ snoozed_until: ago(MIN) }), thread()], NOW)).toBeNull();
  });
});

describe('sidebar model', () => {
  const sessions = {
    a: [
      thread({ session_id: 'a1', updated_at: ago(3 * HOUR) }),
      thread({ session_id: 'a2', updated_at: ago(HOUR) }),
      thread({ session_id: 'a3', pinned: true }),
      thread({ session_id: 'a4', settled: true, settled_at: ago(2 * HOUR) }),
      thread({ session_id: 'a5', archived: true }),
    ],
    b: [
      thread({ session_id: 'b1', title: 'Needle', snoozed_until: new Date(NOW + HOUR).toISOString() }),
      thread({ session_id: 'b2', settled: true, settled_at: ago(HOUR) }),
      thread({ session_id: 'b3' }),
    ],
  };
  const input = {
    projectIds: ['a', 'b'],
    projectSessions: sessions,
    getStatus: () => 'idle' as const,
    nowMs: NOW,
    autoSettleDays: 7,
  };

  it('groups threads across projects and orders each section', () => {
    const model = buildSidebarModel(input);
    expect(model.pinned.map((r) => r.key)).toEqual(['a:a3']);
    expect(model.active.a.map((r) => r.key)).toEqual(['a:a2', 'a:a1']);
    expect(model.active.b.map((r) => r.key)).toEqual(['b:b3']);
    expect(model.snoozed.map((r) => r.key)).toEqual(['b:b1']);
    expect(model.settled.map((r) => r.key)).toEqual(['b:b2', 'a:a4']);
    expect(inboxOrder(model, input.projectIds)).toEqual(['a:a3', 'a:a2', 'a:a1', 'b:b3']);
  });

  it('lists one inbox across projects, folding working threads into their own section', () => {
    const getStatus = (_pid: string, sid: string) => (sid === 'a1' ? ('running' as const) : sid === 'b3' ? ('needs_approval' as const) : ('idle' as const));
    const model = buildSidebarModel({ ...input, getStatus, layout: 'inbox' });
    expect(model.inbox.map((r) => r.key)).toEqual(['a:a2', 'b:b3']);
    expect(model.working.map((r) => r.key)).toEqual(['a:a1']);
    expect(model.pinned.map((r) => r.key)).toEqual(['a:a3']);
    expect(inboxOrder(model, input.projectIds, 'inbox')).toEqual(['a:a3', 'a:a2', 'b:b3']);
    // The folders layout keeps working threads in their project.
    expect(buildSidebarModel({ ...input, getStatus }).active.a.map((r) => r.key)).toEqual(['a:a2', 'a:a1']);
  });

  it('narrows every section to the scoped project', () => {
    const scoped = buildSidebarModel({ ...input, layout: 'inbox', scopeProjectId: 'b' });
    expect(scoped.pinned).toEqual([]);
    expect(scoped.inbox.map((r) => r.key)).toEqual(['b:b3']);
    expect(scoped.settled.map((r) => r.key)).toEqual(['b:b2']);
  });

  it('applies the search query and the archived toggle', () => {
    const found = buildSidebarModel({ ...input, query: 'needle' });
    expect(found.snoozed.map((r) => r.key)).toEqual(['b:b1']);
    expect(found.active.a).toEqual([]);
    expect(buildSidebarModel({ ...input, showArchived: true }).active.a.map((r) => r.key)).toContain('a:a5');
  });

  it('moves on to the row below the one that left, wrapping at the end', () => {
    const order = ['p', 'a', 'b', 'c'];
    expect(nextThreadKey(order, 'a')).toBe('b');
    expect(nextThreadKey(order, 'c')).toBe('p');
    expect(nextThreadKey(['only'], 'only')).toBeNull();
    expect(nextThreadKey(order, 'gone')).toBe('p');
  });
});

describe('summarizeDrawerActivity', () => {
  it('excludes the active thread so a lone running or waiting thread shows no drawer badge', () => {
    const sessions = { a: [thread({ session_id: 'a1' })] };
    expect(
      summarizeDrawerActivity({
        activeKey: 'a:a1',
        projectIds: ['a'],
        projectSessions: sessions,
        threadStatusMap: { 'a:a1': 'running' },
        nowMs: NOW,
      }),
    ).toEqual({ attention: 0, unread: 0, running: 0 });

    expect(
      summarizeDrawerActivity({
        activeKey: 'a:a1',
        projectIds: ['a'],
        projectSessions: sessions,
        threadStatusMap: { 'a:a1': 'needs_approval' },
        nowMs: NOW,
      }),
    ).toEqual({ attention: 0, unread: 0, running: 0 });
  });

  it('counts other threads needing input, unread (done/failed/woke), and running across projects', () => {
    const sessions = {
      a: [
        thread({ session_id: 'active', last_run_status: 'completed', last_run_completed_at: ago(MIN) }),
        thread({ session_id: 'done', last_run_status: 'completed', last_run_completed_at: ago(5 * MIN) }),
        thread({ session_id: 'failed', last_run_status: 'failed', last_run_completed_at: ago(3 * MIN) }),
        thread({ session_id: 'seen', last_run_status: 'completed', last_run_completed_at: ago(10 * MIN), last_visited_at: ago(MIN) }),
        thread({ session_id: 'archived', archived: true, last_run_status: 'completed', last_run_completed_at: ago(MIN) }),
      ],
      b: [
        thread({ session_id: 'woke', snoozed_until: ago(2 * MIN), last_visited_at: ago(HOUR) }),
        thread({ session_id: 'snoozed', snoozed_until: new Date(NOW + HOUR).toISOString() }),
        thread({ session_id: 'approval' }),
        thread({ session_id: 'working' }),
      ],
    };
    const counts = summarizeDrawerActivity({
      activeKey: 'a:active',
      projectIds: ['a', 'b'],
      projectSessions: sessions,
      threadStatusMap: {
        'a:active': 'running',
        'b:approval': 'needs_approval',
        'b:working': 'running',
        'b:unlisted-live': 'needs_answer',
        'removed:stale': 'running',
      },
      nowMs: NOW,
    });
    // approval + unlisted-live = 2 attention; done + failed + woke = 3 unread; working = 1 running.
    // active, seen, archived, snoozed, and removed project threads are excluded.
    expect(counts).toEqual({ attention: 2, unread: 3, running: 1 });
  });
});
