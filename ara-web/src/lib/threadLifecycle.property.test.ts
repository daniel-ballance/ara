import fc from 'fast-check';
import { describe, expect, it } from 'vitest';
import {
  AUTO_SETTLE_DAY_CHOICES,
  buildSidebarModel,
  canTriage,
  compactAge,
  hasUnseenCompletion,
  inboxOrder,
  isSettled,
  isSnoozed,
  nextLifecycleDeadline,
  nextThreadKey,
  parseCustomSnooze,
  resolveRowStatus,
  rowRecedes,
  snoozeOptions,
  snoozeRemaining,
  threadSection,
  toLocalInputValue,
  wokeAt,
  workingDuration,
  type SidebarLayout,
} from './threadLifecycle';
import type { SessionSummary, ThreadStatus } from './types';

const options = { numRuns: 100, seed: 42 };
const BASE_MS = Date.parse('2026-12-05T12:00:00Z');
const DAY_MS = 86_400_000;

const threadStatusArb: fc.Arbitrary<ThreadStatus> = fc.constantFrom(
  'idle',
  'running',
  'needs_approval',
  'needs_answer',
  'error',
);

const runStatusArb = fc.constantFrom<'completed' | 'failed' | 'cancelled' | null>(
  'completed',
  'failed',
  'cancelled',
  null,
);

const autoSettleArb = fc.constantFrom<number | null>(...AUTO_SETTLE_DAY_CHOICES);
const layoutArb = fc.constantFrom<SidebarLayout>('inbox', 'folders');

/** Valid ISO timestamps spread ±45 days around BASE_MS. */
const isoNearBaseArb = fc
  .integer({ min: -45 * DAY_MS, max: 45 * DAY_MS })
  .map((delta) => new Date(BASE_MS + delta).toISOString());

const optionalIsoArb = fc.oneof(fc.constant(null), fc.constant(undefined), isoNearBaseArb);

function sessionArb(idPrefix = 's'): fc.Arbitrary<SessionSummary> {
  return fc
    .record({
      idNum: fc.integer({ min: 1, max: 9999 }),
      title: fc.constantFrom('', 'Fix mobile header', 'Add project chat', 'Canvas chart', 'QA sweep'),
      model: fc.oneof(fc.constant(null), fc.constantFrom('gpt-6-luna', 'gemini-4-neon')),
      branch: fc.oneof(fc.constant(null), fc.constantFrom('main', 'feat/ui', 'fix/a11y')),
      created_at: isoNearBaseArb,
      updated_at: isoNearBaseArb,
      message_count: fc.integer({ min: 0, max: 500 }),
      pinned: fc.boolean(),
      archived: fc.boolean(),
      settled: fc.boolean(),
      settled_at: optionalIsoArb,
      unsettled_at: optionalIsoArb,
      snoozed_until: optionalIsoArb,
      last_visited_at: optionalIsoArb,
      last_run_status: runStatusArb,
      last_run_completed_at: optionalIsoArb,
    })
    .map(({ idNum, ...rest }) => ({
      session_id: `${idPrefix}-${idNum}`,
      ...rest,
    }));
}

describe('threadLifecycle properties', () => {
  it('never hides a thread that demands user attention in snoozed or settled', () => {
    fc.assert(
      fc.property(
        sessionArb(),
        threadStatusArb,
        fc.integer({ min: -10 * DAY_MS, max: 40 * DAY_MS }),
        autoSettleArb,
        (session, live, nowDelta, autoSettleDays) => {
          const nowMs = BASE_MS + nowDelta;
          const expectsAttention =
            live === 'running' ||
            live === 'needs_approval' ||
            live === 'needs_answer' ||
            (live === 'error' && (hasUnseenCompletion(session) || !session.last_run_completed_at));

          if (expectsAttention) {
            expect(isSnoozed(session, live, nowMs)).toBe(false);
            expect(isSettled(session, live, nowMs, autoSettleDays)).toBe(false);
            const sec = threadSection(session, live, nowMs, autoSettleDays);
            expect(sec === 'pinned' || sec === 'active').toBe(true);
          }

          // canTriage is strictly idle or error
          expect(canTriage(live)).toBe(live === 'idle' || live === 'error');
        },
      ),
      options,
    );
  });

  it('enforces strict row status precedence and receding rule', () => {
    fc.assert(
      fc.property(
        sessionArb(),
        threadStatusArb,
        fc.integer({ min: -10 * DAY_MS, max: 40 * DAY_MS }),
        fc.boolean(),
        (session, live, nowDelta, isActive) => {
          const nowMs = BASE_MS + nowDelta;
          const status = resolveRowStatus(session, live, nowMs);

          if (live === 'needs_approval') {
            expect(status?.kind).toBe('approval');
          } else if (live === 'needs_answer') {
            expect(status?.kind).toBe('input');
          } else if (live === 'running') {
            expect(status?.kind).toBe('working');
          } else {
            const unseen = hasUnseenCompletion(session);
            if ((session.last_run_status === 'failed' && unseen) || (live === 'error' && !session.last_run_completed_at)) {
              expect(status?.kind).toBe('failed');
            } else if (wokeAt(session, nowMs) !== null) {
              expect(status?.kind).toBe('woke');
            } else if (unseen) {
              expect(status?.kind).toBe('done');
            } else {
              expect(status).toBeNull();
            }
          }

          expect(rowRecedes(status, isActive)).toBe(!isActive && status?.kind === 'working');
        },
      ),
      options,
    );
  });

  it('clears unseen completion and woke markers once visited at or after completion and wake time', () => {
    fc.assert(
      fc.property(
        sessionArb(),
        fc.integer({ min: 0, max: 60 * DAY_MS }),
        (session, extraMs) => {
          const completedMs = session.last_run_completed_at ? Date.parse(session.last_run_completed_at) : BASE_MS;
          const snoozedMs = session.snoozed_until ? Date.parse(session.snoozed_until) : BASE_MS;
          const visitMs = Math.max(BASE_MS, completedMs, snoozedMs) + extraMs;
          const visited: SessionSummary = {
            ...session,
            last_visited_at: new Date(visitMs).toISOString(),
          };

          expect(hasUnseenCompletion(visited)).toBe(false);
          expect(wokeAt(visited, visitMs)).toBeNull();
          expect(resolveRowStatus(visited, 'idle', visitMs)).toBeNull();
          if (visited.last_run_completed_at) {
            expect(resolveRowStatus(visited, 'error', visitMs)).toBeNull();
          }
        },
      ),
      options,
    );
  });

  it('transitions snoozed idle threads cleanly at nextLifecycleDeadline', () => {
    fc.assert(
      fc.property(
        fc.array(sessionArb(), { maxLength: 12 }),
        fc.integer({ min: -5 * DAY_MS, max: 5 * DAY_MS }),
        (sessions, nowDelta) => {
          const nowMs = BASE_MS + nowDelta;
          const deadline = nextLifecycleDeadline(sessions, nowMs);

          const futureSnoozes = sessions
            .map((s) => (s.snoozed_until ? Date.parse(s.snoozed_until) : Number.NaN))
            .filter((ms) => !Number.isNaN(ms) && ms > nowMs);

          if (futureSnoozes.length === 0) {
            expect(deadline).toBeNull();
            return;
          }

          expect(deadline).not.toBeNull();
          expect(deadline!).toBeGreaterThan(nowMs);
          expect(deadline).toBe(Math.min(...futureSnoozes));

          // Every session hitting that exact deadline stops being snoozed at t = deadline
          const hitting = sessions.filter((s) => s.snoozed_until && Date.parse(s.snoozed_until) === deadline);
          expect(hitting.length).toBeGreaterThan(0);
          for (const s of hitting) {
            expect(isSnoozed(s, 'idle', deadline! - 1)).toBe(true);
            expect(isSnoozed(s, 'idle', deadline!)).toBe(false);
            const visitedMs = s.last_visited_at ? Date.parse(s.last_visited_at) : null;
            if (!s.settled && (visitedMs === null || visitedMs < deadline!)) {
              expect(wokeAt(s, deadline!)).toBe(deadline);
            } else {
              expect(wokeAt(s, deadline!)).toBeNull();
            }
          }
        },
      ),
      options,
    );
  });

  it('keeps auto-settle monotonic and never auto-settles pinned, disabled, or unseen-completion threads', () => {
    fc.assert(
      fc.property(
        sessionArb(),
        autoSettleArb,
        fc.integer({ min: 0, max: 20 * DAY_MS }),
        fc.integer({ min: 1, max: 40 * DAY_MS }),
        (raw, autoSettleDays, offsetMs, advanceMs) => {
          const session: SessionSummary = { ...raw, settled: false };
          const t1 = BASE_MS + offsetMs;
          const t2 = t1 + advanceMs;

          if (autoSettleDays === null || session.pinned || hasUnseenCompletion(session)) {
            expect(isSettled(session, 'idle', t1, autoSettleDays)).toBe(false);
            expect(isSettled(session, 'idle', t2, autoSettleDays)).toBe(false);
            return;
          }

          // Once settled at t1, advancing time to t2 keeps it settled
          if (isSettled(session, 'idle', t1, autoSettleDays)) {
            expect(isSettled(session, 'idle', t2, autoSettleDays)).toBe(true);
          }
        },
      ),
      options,
    );
  });

  it('partitions every qualifying thread into exactly one sidebar section with monotonic filtering', () => {
    const projectIdsArb = fc.uniqueArray(fc.constantFrom('p1', 'p2', 'p3', 'scratch'), { minLength: 1, maxLength: 4 });
    fc.assert(
      fc.property(
        projectIdsArb,
        fc.array(fc.tuple(fc.constantFrom('p1', 'p2', 'p3', 'scratch'), sessionArb(), threadStatusArb), {
          maxLength: 20,
        }),
        layoutArb,
        autoSettleArb,
        fc.boolean(),
        fc.constantFrom('', 'fix', 'canvas', 'main', 'gpt-6-luna', 'nonexistent-zz'),
        fc.oneof(fc.constant(null), fc.constantFrom('p1', 'p2', 'p3', 'scratch', 'unknown-proj')),
        (projectIds, entries, layout, autoSettleDays, showArchived, query, scopeProjectId) => {
          // Deduplicate session_id per project to mirror real SessionStore invariant
          const projectSessions: Record<string, SessionSummary[]> = {};
          const statusMap = new Map<string, ThreadStatus>();
          for (const pid of projectIds) projectSessions[pid] = [];
          const seenPerProject = new Map<string, Set<string>>();

          for (const [pid, s, st] of entries) {
            if (!projectSessions[pid]) continue;
            let seen = seenPerProject.get(pid);
            if (!seen) {
              seen = new Set();
              seenPerProject.set(pid, seen);
            }
            if (seen.has(s.session_id)) continue;
            seen.add(s.session_id);
            projectSessions[pid].push(s);
            statusMap.set(`${pid}:${s.session_id}`, st);
          }

          const getStatus = (pid: string, sid: string): ThreadStatus => statusMap.get(`${pid}:${sid}`) ?? 'idle';
          const baseInput = {
            projectIds,
            projectSessions,
            getStatus,
            nowMs: BASE_MS,
            autoSettleDays,
            showArchived,
            layout,
          };

          const full = buildSidebarModel(baseInput);
          const filtered = buildSidebarModel({ ...baseInput, query, scopeProjectId });

          const collectKeys = (m: ReturnType<typeof buildSidebarModel>): string[] => {
            const activeKeys =
              layout === 'inbox'
                ? [...m.inbox.map((r) => r.key), ...m.working.map((r) => r.key)]
                : projectIds.flatMap((pid) => (m.active[pid] ?? []).map((r) => r.key));
            return [
              ...m.pinned.map((r) => r.key),
              ...activeKeys,
              ...m.snoozed.map((r) => r.key),
              ...m.settled.map((r) => r.key),
            ];
          };

          // Complete & disjoint partition for full model
          const expectedFull = new Set<string>();
          for (const pid of projectIds) {
            for (const s of projectSessions[pid] ?? []) {
              if (!s.archived || showArchived) expectedFull.add(`${pid}:${s.session_id}`);
            }
          }
          const fullKeys = collectKeys(full);
          expect(new Set(fullKeys).size).toBe(fullKeys.length);
          expect(new Set(fullKeys)).toEqual(expectedFull);

          // Layout invariants
          if (layout === 'folders') {
            expect(full.inbox).toHaveLength(0);
            expect(full.working).toHaveLength(0);
          } else {
            for (const w of full.working) {
              expect(w.status?.kind).toBe('working');
              expect(w.section).toBe('active');
            }
            const folderActiveKeys = projectIds.flatMap((pid) => (full.active[pid] ?? []).map((r) => r.key));
            expect(new Set(full.inbox.map((r) => r.key))).toEqual(new Set(folderActiveKeys));
          }

          // Filtered + scoped model is always a subset of full model, with no duplicates
          const filteredKeys = collectKeys(filtered);
          expect(new Set(filteredKeys).size).toBe(filteredKeys.length);
          for (const key of filteredKeys) {
            expect(expectedFull.has(key)).toBe(true);
            if (scopeProjectId) {
              expect(key.startsWith(`${scopeProjectId}:`)).toBe(true);
            }
          }

          // inboxOrder matches pinned + active/inbox exactly without duplicates
          const order = inboxOrder(filtered, projectIds, layout);
          const expectedOrderKeys = [
            ...filtered.pinned.map((r) => r.key),
            ...(layout === 'inbox'
              ? filtered.inbox.map((r) => r.key)
              : projectIds.flatMap((pid) => (filtered.active[pid] ?? []).map((r) => r.key))),
          ];
          expect(order).toEqual(expectedOrderKeys);
          expect(new Set(order).size).toBe(order.length);
        },
      ),
      options,
    );
  });

  it('produces strictly future, sorted, minute-unique snooze options', () => {
    fc.assert(
      fc.property(fc.integer({ min: -365 * DAY_MS, max: 365 * DAY_MS }), (deltaMs) => {
        const now = new Date(BASE_MS + deltaMs);
        const opts = snoozeOptions(now);
        expect(opts.length).toBeGreaterThanOrEqual(3);
        expect(opts.length).toBeLessThanOrEqual(5);
        let prevMinute = -Infinity;
        for (const opt of opts) {
          const ms = Date.parse(opt.until);
          expect(Number.isNaN(ms)).toBe(false);
          expect(ms).toBeGreaterThan(now.getTime());
          const minute = Math.floor(ms / 60_000);
          expect(minute).toBeGreaterThan(prevMinute);
          prevMinute = minute;
          expect(opt.label.length).toBeGreaterThan(0);
          expect(opt.when.length).toBeGreaterThan(0);
        }
      }),
      options,
    );
  });

  it('round-trips future custom snooze inputs and rejects past or malformed inputs', () => {
    fc.assert(
      fc.property(
        fc.integer({ min: 2, max: 60 * 24 * 30 }),
        fc.oneof(fc.string({ maxLength: 24 }), fc.constantFrom('', '2026-13-99T99:99', 'not-a-date')),
        (futureMinutes, garbage) => {
          const target = new Date(BASE_MS + futureMinutes * 60_000);
          target.setSeconds(0, 0);
          const formatted = toLocalInputValue(target);
          const parsed = parseCustomSnooze(formatted, BASE_MS);
          expect(parsed).not.toBeNull();
          expect(Date.parse(parsed!)).toBe(target.getTime());

          // At or after target time must be rejected
          expect(parseCustomSnooze(formatted, target.getTime())).toBeNull();
          expect(parseCustomSnooze(formatted, target.getTime() + 1000)).toBeNull();

          // Malformed inputs return null or a strictly future ISO string (never NaN/throw)
          const g = parseCustomSnooze(garbage, BASE_MS);
          if (g !== null) {
            expect(Date.parse(g)).toBeGreaterThan(BASE_MS);
          }
        },
      ),
      options,
    );
  });

  it('picks a valid next thread key that never repeats the removed key', () => {
    fc.assert(
      fc.property(
        fc.uniqueArray(fc.string({ minLength: 1, maxLength: 8 }), { maxLength: 15 }),
        fc.string({ minLength: 1, maxLength: 8 }),
        (keys, current) => {
          const next = nextThreadKey(keys, current);
          const remaining = keys.filter((k) => k !== current);
          if (remaining.length === 0) {
            expect(next).toBeNull();
          } else {
            expect(next).not.toBeNull();
            expect(next).not.toBe(current);
            expect(remaining).toContain(next);
          }
        },
      ),
      options,
    );
  });

  it('formats ages, working durations, and snooze remainders without NaN or negative outputs', () => {
    const arbitraryIso = fc.oneof(
      fc.constant(null),
      fc.constant(undefined),
      fc.string({ maxLength: 24 }),
      isoNearBaseArb,
    );
    fc.assert(
      fc.property(arbitraryIso, fc.integer({ min: -30 * DAY_MS, max: 30 * DAY_MS }), (iso, delta) => {
        const nowMs = BASE_MS + delta;
        for (const out of [compactAge(iso, nowMs), workingDuration(iso, nowMs), snoozeRemaining(iso, nowMs)]) {
          expect(typeof out).toBe('string');
          expect(out).not.toContain('NaN');
          expect(out).not.toContain('Infinity');
          expect(out.startsWith('-')).toBe(false);
        }
      }),
      options,
    );
  });
});
