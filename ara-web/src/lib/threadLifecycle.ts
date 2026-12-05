/**
 * Thread lifecycle rules for the sidebar inbox: which section a thread sits in
 * (pinned / active / snoozed / settled), the status it shows, and snooze times.
 *
 * Pure functions over the persisted `SessionSummary` plus the live `ThreadStatus`;
 * `nowMs` is always passed in so callers decide when the answer is re-evaluated.
 */
import type { IconName } from './icons';
import type { SessionSummary, ThreadStatus } from './types';

export type ThreadSection = 'pinned' | 'active' | 'snoozed' | 'settled';

/**
 * How active threads are laid out: one inbox across every project (working threads fold
 * into their own shelf), or grouped into a folder per project.
 */
export type SidebarLayout = 'inbox' | 'folders';
export const DEFAULT_SIDEBAR_LAYOUT: SidebarLayout = 'inbox';

export type RowStatusKind = 'approval' | 'input' | 'working' | 'failed' | 'woke' | 'done';

export interface RowStatus {
  kind: RowStatusKind;
  label: string;
  icon: IconName;
}

/** Threads with no activity for this long settle on their own. `null` turns it off. */
export const DEFAULT_AUTO_SETTLE_DAYS = 7;
export const AUTO_SETTLE_DAY_CHOICES: ReadonlyArray<number | null> = [1, 3, 7, 14, 30, null];

const DAY_MS = 86_400_000;

function parse(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const ms = Date.parse(iso);
  return Number.isNaN(ms) ? null : ms;
}

/** A finished run can be triaged (settled, snoozed); a working or waiting one cannot. */
export function canTriage(live: ThreadStatus): boolean {
  return live === 'idle' || live === 'error';
}

/** Working, waiting on the user, or failed and not yet looked at: the thread must stay in view. */
function demandsAttention(s: SessionSummary, live: ThreadStatus): boolean {
  if (live === 'error') return hasUnseenCompletion(s) || !s.last_run_completed_at;
  return live !== 'idle';
}

/** The latest run finished (or failed) after the user last looked at the thread. */
export function hasUnseenCompletion(s: SessionSummary): boolean {
  if (s.last_run_status !== 'completed' && s.last_run_status !== 'failed') return false;
  const completed = parse(s.last_run_completed_at);
  if (completed === null) return false;
  const visited = parse(s.last_visited_at);
  return visited === null || completed > visited;
}

export function isSnoozed(s: SessionSummary, live: ThreadStatus, nowMs: number): boolean {
  const until = parse(s.snoozed_until);
  return until !== null && until > nowMs && !demandsAttention(s, live);
}

/** When a snooze ran out and the user has not opened the thread since; otherwise `null`. */
export function wokeAt(s: SessionSummary, nowMs: number): number | null {
  const until = parse(s.snoozed_until);
  if (until === null || until > nowMs || s.settled) return null;
  const visited = parse(s.last_visited_at);
  return visited === null || visited < until ? until : null;
}

function lastActivityMs(s: SessionSummary): number {
  return Math.max(
    parse(s.created_at) ?? 0,
    parse(s.updated_at) ?? 0,
    parse(s.unsettled_at) ?? 0,
    parse(s.last_run_completed_at) ?? 0,
    parse(s.snoozed_until) ?? 0,
  );
}

export function isSettled(
  s: SessionSummary,
  live: ThreadStatus,
  nowMs: number,
  autoSettleDays: number | null,
): boolean {
  if (demandsAttention(s, live)) return false;
  if (s.settled) return true;
  if (autoSettleDays === null || s.pinned || hasUnseenCompletion(s)) return false;
  return nowMs - lastActivityMs(s) > autoSettleDays * DAY_MS;
}

export function threadSection(
  s: SessionSummary,
  live: ThreadStatus,
  nowMs: number,
  autoSettleDays: number | null,
): ThreadSection {
  if (isSnoozed(s, live, nowMs)) return 'snoozed';
  if (isSettled(s, live, nowMs, autoSettleDays)) return 'settled';
  return s.pinned ? 'pinned' : 'active';
}

/** The status a row shows instead of its timestamp, in precedence order; `null` = just the time. */
export function resolveRowStatus(
  s: SessionSummary,
  live: ThreadStatus,
  nowMs: number,
): RowStatus | null {
  if (live === 'needs_approval') return { kind: 'approval', label: 'Approval', icon: 'shield-alert' };
  if (live === 'needs_answer') return { kind: 'input', label: 'Input', icon: 'message-circle-question' };
  if (live === 'running') return { kind: 'working', label: 'Working', icon: 'circle-dashed' };
  const unseen = hasUnseenCompletion(s);
  // A failure the user has already opened falls back to a plain row.
  if ((s.last_run_status === 'failed' && unseen) || (live === 'error' && !s.last_run_completed_at)) {
    return { kind: 'failed', label: 'Failed', icon: 'circle-alert' };
  }
  if (wokeAt(s, nowMs) !== null) return { kind: 'woke', label: 'Woke', icon: 'alarm-clock' };
  if (unseen) return { kind: 'done', label: 'Done', icon: 'circle-check' };
  return null;
}

/** Working rows step back so the threads that need the user stand out. */
export function rowRecedes(status: RowStatus | null, active: boolean): boolean {
  return !active && status?.kind === 'working';
}

/** Compact age: "now", "5m", "3h", "2d", then a short date. */
export function compactAge(iso: string | null | undefined, nowMs: number): string {
  const ts = parse(iso);
  if (ts === null) return '';
  const sec = Math.max(0, Math.round((nowMs - ts) / 1000));
  if (sec < 60) return 'now';
  if (sec < 3600) return `${Math.floor(sec / 60)}m`;
  if (sec < 86_400) return `${Math.floor(sec / 3600)}h`;
  const days = Math.floor(sec / 86_400);
  if (days < 7) return `${days}d`;
  return new Date(ts).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

/** How long a run has been going: "8s", "3m 05s", "1h 12m". */
export function workingDuration(startedAt: string | null | undefined, nowMs: number): string {
  const ts = parse(startedAt);
  if (ts === null) return '';
  const sec = Math.max(0, Math.floor((nowMs - ts) / 1000));
  if (sec < 60) return `${sec}s`;
  if (sec < 3600) return `${Math.floor(sec / 60)}m ${String(sec % 60).padStart(2, '0')}s`;
  return `${Math.floor(sec / 3600)}h ${Math.floor((sec % 3600) / 60)}m`;
}

/** `datetime-local` value (local wall time, minute precision) for a custom snooze field. */
export function toLocalInputValue(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/** Parse a custom snooze field; `null` unless it is a valid time in the future. */
export function parseCustomSnooze(value: string, nowMs: number): string | null {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(value)) return null;
  const ms = new Date(value).getTime();
  return Number.isNaN(ms) || ms <= nowMs ? null : new Date(ms).toISOString();
}

/** Time left on a snooze: "45m", "3h", "2d" ("now" once it is due). */
export function snoozeRemaining(until: string | null | undefined, nowMs: number): string {
  const ts = parse(until);
  if (ts === null || ts <= nowMs) return 'now';
  const minutes = Math.max(1, Math.ceil((ts - nowMs) / 60_000));
  if (minutes < 60) return `${minutes}m`;
  if (minutes < 1440) return `${Math.ceil(minutes / 60)}h`;
  return `${Math.ceil(minutes / 1440)}d`;
}

export interface SnoozeOption {
  id: string;
  label: string;
  /** The wake time as the user reads it, e.g. "3:00 PM" or "Mon 9:00 AM". */
  when: string;
  until: string;
}

/** Snooze presets from `now`: in 1 hour, in 3 hours, this evening, tomorrow morning, next week. */
export function snoozeOptions(now: Date): SnoozeOption[] {
  const time = (d: Date) => d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
  const dayTime = (d: Date) => `${d.toLocaleDateString(undefined, { weekday: 'short' })} ${time(d)}`;
  const at = (daysAhead: number, hour: number) => {
    const d = new Date(now);
    d.setDate(d.getDate() + daysAhead);
    d.setHours(hour, 0, 0, 0);
    return d;
  };
  const inHours = (h: number) => new Date(now.getTime() + h * 3_600_000);
  const daysToMonday = (8 - now.getDay()) % 7 || 7;

  const candidates: Array<{ id: string; label: string; date: Date; withDay: boolean }> = [
    { id: 'after:60', label: 'In 1 hour', date: inHours(1), withDay: false },
    { id: 'after:180', label: 'In 3 hours', date: inHours(3), withDay: false },
    { id: 'at:today:18', label: 'This evening', date: at(0, 18), withDay: false },
    { id: 'at:tomorrow:9', label: 'Tomorrow', date: at(1, 9), withDay: false },
    { id: 'at:monday:9', label: 'Next week', date: at(daysToMonday, 9), withDay: true },
  ];
  const seen = new Set<number>();
  return candidates
    .filter((c) => c.date.getTime() > now.getTime())
    .sort((a, b) => a.date.getTime() - b.date.getTime())
    .filter((c) => {
      const minute = Math.floor(c.date.getTime() / 60_000);
      if (seen.has(minute)) return false;
      seen.add(minute);
      return true;
    })
    .map((c) => ({
      id: c.id,
      label: c.label,
      when: c.withDay ? dayTime(c.date) : time(c.date),
      until: c.date.toISOString(),
    }));
}

/** The earliest future instant at which some thread changes section (a snooze ending). */
export function nextLifecycleDeadline(sessions: Iterable<SessionSummary>, nowMs: number): number | null {
  let next: number | null = null;
  for (const s of sessions) {
    const until = parse(s.snoozed_until);
    if (until !== null && until > nowMs && (next === null || until < next)) next = until;
  }
  return next;
}

/**
 * Where to go after the open thread leaves the list (settled or snoozed): the next row
 * below it, wrapping to the top. `null` when it was the only row.
 */
export function nextThreadKey(orderedKeys: readonly string[], currentKey: string): string | null {
  const idx = orderedKeys.indexOf(currentKey);
  const rest = orderedKeys.filter((k) => k !== currentKey);
  if (rest.length === 0) return null;
  if (idx === -1) return rest[0];
  return rest[idx % rest.length];
}

export interface SidebarRow {
  /** `${projectId}:${sessionId}` */
  key: string;
  projectId: string;
  session: SessionSummary;
  live: ThreadStatus;
  status: RowStatus | null;
  section: ThreadSection;
}

export interface SidebarModel {
  /** Pinned threads from every project, shown above the project folders. */
  pinned: SidebarRow[];
  /** Active threads per project, keyed by project id (the `folders` layout). */
  active: Record<string, SidebarRow[]>;
  /** Active threads from every project, newest first (the `inbox` layout). */
  inbox: SidebarRow[];
  /** `inbox` layout only: threads that are working and do not need the user yet. */
  working: SidebarRow[];
  snoozed: SidebarRow[];
  settled: SidebarRow[];
}

export interface SidebarModelInput {
  /** Project ids in display order. */
  projectIds: readonly string[];
  projectSessions: Record<string, SessionSummary[]>;
  getStatus: (projectId: string, sessionId: string) => ThreadStatus;
  nowMs: number;
  autoSettleDays: number | null;
  query?: string;
  showArchived?: boolean;
  layout?: SidebarLayout;
  /** Restrict every section to one project (the inbox's project filter). */
  scopeProjectId?: string | null;
}

function newestFirst(a: SidebarRow, b: SidebarRow): number {
  return b.session.updated_at.localeCompare(a.session.updated_at) || a.key.localeCompare(b.key);
}

/** Sort every visible thread into the sidebar's sections. */
export function buildSidebarModel(input: SidebarModelInput): SidebarModel {
  const q = (input.query ?? '').trim().toLowerCase();
  const layout = input.layout ?? 'folders';
  const model: SidebarModel = { pinned: [], active: {}, inbox: [], working: [], snoozed: [], settled: [] };
  for (const projectId of input.projectIds) {
    if (input.scopeProjectId && projectId !== input.scopeProjectId) continue;
    const rows: SidebarRow[] = [];
    for (const session of input.projectSessions[projectId] ?? []) {
      if (session.archived && !input.showArchived) continue;
      if (q) {
        const hay =
          `${session.title || 'New thread'} ${session.session_id} ${session.model ?? ''} ${session.branch ?? ''}`.toLowerCase();
        if (!hay.includes(q)) continue;
      }
      const live = input.getStatus(projectId, session.session_id);
      const row: SidebarRow = {
        key: `${projectId}:${session.session_id}`,
        projectId,
        session,
        live,
        status: resolveRowStatus(session, live, input.nowMs),
        section: threadSection(session, live, input.nowMs, input.autoSettleDays),
      };
      if (row.section === 'pinned') model.pinned.push(row);
      else if (row.section === 'snoozed') model.snoozed.push(row);
      else if (row.section === 'settled') model.settled.push(row);
      else if (layout === 'inbox' && row.status?.kind === 'working') model.working.push(row);
      else rows.push(row);
    }
    model.active[projectId] = rows.sort(newestFirst);
    if (layout === 'inbox') model.inbox.push(...rows);
  }
  model.pinned.sort(newestFirst);
  model.inbox.sort(newestFirst);
  model.working.sort(newestFirst);
  // Soonest wake first; most recently settled first.
  model.snoozed.sort(
    (a, b) =>
      (a.session.snoozed_until ?? '').localeCompare(b.session.snoozed_until ?? '') || a.key.localeCompare(b.key),
  );
  const settledAt = (r: SidebarRow) => r.session.settled_at ?? r.session.updated_at;
  model.settled.sort((a, b) => settledAt(b).localeCompare(settledAt(a)) || a.key.localeCompare(b.key));
  return model;
}

/** Row keys in the order the sidebar lists the threads still in play (pinned, then active). */
export function inboxOrder(
  model: SidebarModel,
  projectIds: readonly string[],
  layout: SidebarLayout = 'folders',
): string[] {
  return [
    ...model.pinned.map((r) => r.key),
    ...(layout === 'inbox'
      ? model.inbox.map((r) => r.key)
      : projectIds.flatMap((pid) => (model.active[pid] ?? []).map((r) => r.key))),
  ];
}

export interface DrawerActivity {
  /** Other threads paused on tool approval or an AskUser prompt. */
  attention: number;
  /** Other visible threads with an unseen completion, failure, or expired snooze. */
  unread: number;
  /** Other threads actively running a turn. */
  running: number;
}

export interface DrawerActivityInput {
  /** `${activeProjectId}:${activeThreadId}` — excluded so the drawer reflects only other threads. */
  activeKey: string;
  /** Visible project ids in the sidebar; when empty, falls back to keys in `projectSessions` / `threadStatusMap`. */
  projectIds: readonly string[];
  projectSessions: Record<string, SessionSummary[]>;
  threadStatusMap: Record<string, ThreadStatus>;
  nowMs: number;
}

/**
 * Summarize thread activity inside the drawer, excluding the thread currently on screen.
 * Mirrors `resolveRowStatus` so the top-left drawer badge only flags other threads that
 * need input, have an unseen update (`done` / `failed` / `woke`), or are still working.
 */
export function summarizeDrawerActivity(input: DrawerActivityInput): DrawerActivity {
  const counts: DrawerActivity = { attention: 0, unread: 0, running: 0 };
  const seen = new Set<string>([input.activeKey]);
  const scopedProjects = input.projectIds.length > 0 ? new Set(input.projectIds) : null;
  const projectList = input.projectIds.length > 0 ? input.projectIds : Object.keys(input.projectSessions);

  for (const projectId of projectList) {
    for (const session of input.projectSessions[projectId] ?? []) {
      const key = `${projectId}:${session.session_id}`;
      if (seen.has(key)) continue;
      seen.add(key);
      if (session.archived) continue;
      const live = input.threadStatusMap[key] ?? 'idle';
      const status = resolveRowStatus(session, live, input.nowMs);
      if (!status) continue;
      if (status.kind === 'approval' || status.kind === 'input') counts.attention += 1;
      else if (status.kind === 'working') counts.running += 1;
      else counts.unread += 1;
    }
  }

  for (const [key, live] of Object.entries(input.threadStatusMap)) {
    if (seen.has(key)) continue;
    const sep = key.indexOf(':');
    const projectId = sep === -1 ? '' : key.slice(0, sep);
    if (scopedProjects && !scopedProjects.has(projectId)) continue;
    seen.add(key);
    if (live === 'needs_approval' || live === 'needs_answer') counts.attention += 1;
    else if (live === 'running') counts.running += 1;
    else if (live === 'error') counts.unread += 1;
  }

  return counts;
}
