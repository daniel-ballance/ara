import type { SurfaceRecord, TranscriptItem } from './types';
import { truncateMiddle, type ToolIntent } from './toolIntent';
import type { ExtractedDiff } from './editDiff';
import { analyzeToolStep } from './toolStep';

export type WorkStepItem =
  | Extract<TranscriptItem, { kind: 'reasoning' }>
  | Extract<TranscriptItem, { kind: 'tool' }>
  | (Extract<TranscriptItem, { kind: 'notice' }> & { category: 'subagent' | 'compaction' });

export interface EditIndexEntry {
  stepId: string;
  path: string;
  added: number;
  removed: number;
  proposed: boolean;
  detail?: string;
}

export interface EditedFileSummary {
  path: string;
  displayName: string;
  added: number;
  removed: number;
  editCount: number;
  latestStepId: string;
  proposed: boolean;
}

export interface WorkGroupRow {
  rowKind: 'work';
  id: string;
  steps: WorkStepItem[];
  singleTool: Extract<TranscriptItem, { kind: 'tool' }> | null;
  singleToolIntent: ToolIntent | null;
  singleToolDiff: ExtractedDiff | null;
  isActive: boolean;
  hasError: boolean;
  toolCount: number;
  reasoningCount: number;
  errorCount: number;
  diffAdded: number;
  diffRemoved: number;
  edits: EditIndexEntry[];
  editedFiles: EditedFileSummary[];
  durationMs: number | null;
  summaryText: string;
  liveText: string | null;
}

export type TimelineRow =
  | {
      rowKind: 'message';
      id: string;
      item: Extract<TranscriptItem, { kind: 'user' | 'assistant' }>;
    }
  | WorkGroupRow
  | {
      rowKind: 'surface';
      id: string;
      item: Extract<TranscriptItem, { kind: 'a2ui' | 'mcp-app' }>;
    }
  | {
      rowKind: 'inline-surface';
      id: string;
      surface: SurfaceRecord;
    }
  | {
      rowKind: 'promoted-pill';
      id: string;
      surface: SurfaceRecord;
      liveOnCanvas: boolean;
    }
  | {
      rowKind: 'earlier-surfaces';
      id: string;
      surfaces: SurfaceRecord[];
    }
  | {
      rowKind: 'surface-action';
      id: string;
      item: Extract<TranscriptItem, { kind: 'surface-action' }>;
    }
  | {
      rowKind: 'notice';
      id: string;
      item: Extract<TranscriptItem, { kind: 'notice' }>;
    };

/** Deduplicate edit entries by path, summing line stats and disambiguating shared basenames. */
export function summarizeEditedFiles(edits: EditIndexEntry[]): EditedFileSummary[] {
  const map = new Map<string, EditedFileSummary>();
  for (const e of edits) {
    const prev = map.get(e.path);
    if (prev) {
      prev.added += e.added;
      prev.removed += e.removed;
      prev.editCount += 1;
      prev.latestStepId = e.stepId;
      prev.proposed = prev.proposed && e.proposed;
    } else {
      map.set(e.path, {
        path: e.path,
        displayName: e.path.split('/').pop() || e.path,
        added: e.added,
        removed: e.removed,
        editCount: 1,
        latestStepId: e.stepId,
        proposed: e.proposed,
      });
    }
  }
  const files = Array.from(map.values());
  const basenameCounts = new Map<string, number>();
  for (const f of files) {
    basenameCounts.set(f.displayName, (basenameCounts.get(f.displayName) ?? 0) + 1);
  }
  for (const f of files) {
    if ((basenameCounts.get(f.displayName) ?? 0) > 1) {
      const parts = f.path.split('/').filter(Boolean);
      f.displayName = parts.length >= 2 ? parts.slice(-2).join('/') : f.path;
    }
  }
  return files;
}

function isWorkItem(item: TranscriptItem): item is WorkStepItem {
  if (item.kind === 'reasoning' || item.kind === 'tool') return true;
  if (
    item.kind === 'notice' &&
    (item.category === 'subagent' || item.category === 'compaction') &&
    item.level !== 'error'
  ) {
    return true;
  }
  return false;
}

function finalizeWorkGroup(steps: WorkStepItem[], runActive: boolean): WorkGroupRow {
  let toolCount = 0;
  let reasoningCount = 0;
  let errorCount = 0;
  let runningCount = 0;
  let diffAdded = 0;
  let diffRemoved = 0;
  let minStart: number | null = null;
  let maxEnd: number | null = null;
  let liveText: string | null = null;

  const edits: EditIndexEntry[] = [];
  const toolSteps: Array<{
    step: Extract<TranscriptItem, { kind: 'tool' }>;
    intent: ToolIntent;
    diff: ExtractedDiff | null;
    didNotApply: boolean;
  }> = [];

  for (const step of steps) {
    if (step.kind === 'reasoning') {
      reasoningCount++;
      if (!step.done && runActive) {
        runningCount++;
        liveText = 'Thinking…';
      }
      if (step.startedAtMs) {
        minStart = minStart === null ? step.startedAtMs : Math.min(minStart, step.startedAtMs);
      }
      if (step.endedAtMs) {
        maxEnd = maxEnd === null ? step.endedAtMs : Math.max(maxEnd, step.endedAtMs);
      }
    } else if (step.kind === 'tool') {
      toolCount++;
      const { intent, diff, diffs, didNotApply } = analyzeToolStep(step);
      toolSteps.push({ step, intent, diff, didNotApply });

      if (step.status === 'running') {
        runningCount++;
        liveText = intent.label;
      } else if (step.status === 'error') {
        errorCount++;
      }

      for (const { diff: d, detail } of diffs) {
        diffAdded += d.added;
        diffRemoved += d.removed;
        edits.push({
          stepId: step.id,
          path: d.path,
          added: d.added,
          removed: d.removed,
          proposed: d.proposed,
          detail,
        });
      }

      if (step.startedAtMs) {
        minStart = minStart === null ? step.startedAtMs : Math.min(minStart, step.startedAtMs);
      }
      if (step.endedAtMs) {
        maxEnd = maxEnd === null ? step.endedAtMs : Math.max(maxEnd, step.endedAtMs);
      }
    }
  }

  const editedFiles = summarizeEditedFiles(edits);
  const isActive = runActive && runningCount > 0;
  const durationMs =
    minStart !== null && maxEnd !== null && maxEnd >= minStart ? maxEnd - minStart : null;

  // Single-tool group with no reasoning renders directly as one specific disclosure (no nested box).
  const isSinglePureTool = steps.length === 1 && toolSteps.length === 1;
  const singleTool = isSinglePureTool ? toolSteps[0].step : null;
  const singleToolIntent = isSinglePureTool ? toolSteps[0].intent : null;
  const singleToolDiff = isSinglePureTool ? toolSteps[0].diff : null;

  let summaryText: string;
  if (toolCount === 1 && toolSteps.length === 1) {
    summaryText = toolSteps[0].intent.label;
  } else if (toolCount > 1) {
    const readSteps = toolSteps.filter((t) => t.intent.category === 'read');
    const reads = readSteps.length;
    const searches = toolSteps.filter((t) => t.intent.category === 'search').length;
    const shells = toolSteps.filter((t) => t.intent.category === 'shell').length;
    const editWriteSteps = toolSteps.filter(
      (t) => t.intent.category === 'edit' || t.intent.category === 'write',
    );
    const editOps = editWriteSteps.length;

    const parts: string[] = [];
    if (toolCount <= 4) {
      if (reads > 0) {
        const readTargets = new Set(
          readSteps.map((t) => t.intent.target).filter((t): t is string => Boolean(t)),
        );
        const readFileCount = readTargets.size > 0 ? readTargets.size : reads;
        parts.push(`Read ${readFileCount} file${readFileCount === 1 ? '' : 's'}`);
      }
      if (searches > 0) parts.push(`Searched ${searches}×`);
      const appliedEditWriteSteps = editWriteSteps.filter(
        (t) => t.step.status !== 'error' && !t.didNotApply,
      );
      const editWriteTargets = new Set(
        appliedEditWriteSteps.map((t) => t.intent.target).filter((t): t is string => Boolean(t)),
      );
      const editedFileCount =
        editedFiles.length > 0
          ? editedFiles.length
          : editWriteTargets.size > 0
            ? editWriteTargets.size
            : appliedEditWriteSteps.length;
      if (editedFileCount > 0) {
        parts.push(`Edited ${editedFileCount} file${editedFileCount === 1 ? '' : 's'}`);
      }
      if (shells > 0) {
        const lastShell = [...toolSteps].reverse().find((t) => t.intent.category === 'shell');
        parts.push(
          shells === 1 && lastShell?.intent.target
            ? `Ran ${truncateMiddle(lastShell.intent.target, 28)}`
            : `Ran ${shells} ${shells === 1 ? 'command' : 'commands'}`,
        );
      }
      const other = toolCount - reads - searches - editOps - shells;
      if (other > 0) parts.push(`${other} other action${other === 1 ? '' : 's'}`);
    } else {
      parts.push(`${toolCount} tool calls`);
      if (edits.length > 0) parts.push(`${edits.length} edit${edits.length === 1 ? '' : 's'}`);
    }
    if (errorCount > 0) parts.push(`${errorCount} failed`);
    summaryText = parts.join(' · ') || `${toolCount} actions`;
  } else if (reasoningCount > 0) {
    const dur = formatDuration(durationMs);
    summaryText = dur ? `Thought for ${dur}` : 'Thought process';
  } else {
    summaryText = `${steps.length} activity event${steps.length === 1 ? '' : 's'}`;
  }

  return {
    rowKind: 'work',
    id: `work-${steps[0].id}`,
    steps,
    singleTool,
    singleToolIntent,
    singleToolDiff,
    isActive,
    hasError: errorCount > 0,
    toolCount,
    reasoningCount,
    errorCount,
    diffAdded,
    diffRemoved,
    edits,
    editedFiles,
    durationMs,
    summaryText,
    liveText,
  };
}

function surfaceToInlineRow(surface: SurfaceRecord): TimelineRow | null {
  if (surface.placement === 'inline') {
    return { rowKind: 'inline-surface', id: `sf-${surface.instanceId}`, surface };
  }
  if (surface.anchor) {
    // Born inline, then promoted to Canvas (interactive pill) or removed (muted historical label)
    return {
      rowKind: 'promoted-pill',
      id: `pill-${surface.instanceId}`,
      surface,
      liveOnCanvas: surface.placement === 'canvas',
    };
  }
  return null;
}

/** Pure projection from flat AG-UI transcript items + server-owned surfaces into timeline rows. */
export function groupTimelineRows(
  items: TranscriptItem[],
  isRunning: boolean,
  surfacesById?: Record<string, SurfaceRecord>,
): TimelineRow[] {
  const rows: TimelineRow[] = [];
  let pendingWork: WorkStepItem[] = [];

  // Index inline-born surfaces by their stable `anchor.toolCallId`.
  const byToolCallId = new Map<string, SurfaceRecord[]>();
  const unanchoredCommandCards: SurfaceRecord[] = [];
  const byTurn = new Map<number, SurfaceRecord[]>();
  if (surfacesById) {
    for (const rec of Object.values(surfacesById)) {
      if (rec.placement !== 'inline' && !rec.anchor) continue;
      if (rec.placement === 'removed' && !rec.anchor) continue;
      const tcid = rec.anchor?.toolCallId ?? null;
      if (tcid) {
        const bucket = byToolCallId.get(tcid) ?? [];
        bucket.push(rec);
        byToolCallId.set(tcid, bucket);
      } else if (rec.placement === 'inline' || rec.anchor) {
        const turn = rec.anchor?.turnIndex;
        if (typeof turn === 'number' && Number.isInteger(turn) && turn >= 0) {
          const bucket = byTurn.get(turn) ?? [];
          bucket.push(rec);
          byTurn.set(turn, bucket);
        } else {
          unanchoredCommandCards.push(rec);
        }
      }
    }
    for (const bucket of byToolCallId.values()) {
      bucket.sort((a, b) => (a.anchor?.ordinal ?? 0) - (b.anchor?.ordinal ?? 0));
    }
    unanchoredCommandCards.sort((a, b) => a.createdAt.localeCompare(b.createdAt));
  }
  const emittedSurfaceIds = new Set<string>();

  const emitAnchoredForSteps = (steps: WorkStepItem[]) => {
    for (const step of steps) {
      if (step.kind !== 'tool') continue;
      const anchored = byToolCallId.get(step.id);
      if (!anchored) continue;
      for (const rec of anchored) {
        if (emittedSurfaceIds.has(rec.instanceId)) continue;
        emittedSurfaceIds.add(rec.instanceId);
        const row = surfaceToInlineRow(rec);
        if (row) rows.push(row);
      }
    }
  };

  const flushWork = () => {
    if (pendingWork.length === 0) return;
    const steps = pendingWork;
    pendingWork = [];
    rows.push(finalizeWorkGroup(steps, isRunning));
    emitAnchoredForSteps(steps);
  };

  let turn = 0;
  for (const item of items) {
    if (item.kind === 'assistant' && !item.text.trim()) {
      continue;
    }

    if (isWorkItem(item)) {
      pendingWork.push(item);
      continue;
    }

    flushWork();

    if (item.kind === 'user' || (item.kind === 'surface-action' && item.mode === 'turn')) {
      for (const rec of byTurn.get(turn) ?? []) {
        const row = surfaceToInlineRow(rec);
        if (row) rows.push(row);
      }
      byTurn.delete(turn);
      turn += 1;
    }
    if (item.kind === 'user' || item.kind === 'assistant') {
      rows.push({ rowKind: 'message', id: item.id, item });
    } else if (item.kind === 'surface-action') {
      rows.push({ rowKind: 'surface-action', id: item.id, item });
    } else if (item.kind === 'a2ui' || item.kind === 'mcp-app') {
      rows.push({ rowKind: 'surface', id: item.id, item });
    } else if (item.kind === 'notice') {
      rows.push({ rowKind: 'notice', id: item.id, item });
    }
  }

  flushWork();

  // Any inline-born cards whose anchored toolCallId was compacted away land in a
  // collapsed "Earlier cards (N)" disclosure at the top of the transcript.
  const orphanedAfterCompaction: SurfaceRecord[] = [];
  for (const bucket of byToolCallId.values()) {
    for (const rec of bucket) {
      if (!emittedSurfaceIds.has(rec.instanceId) && rec.placement === 'inline') {
        orphanedAfterCompaction.push(rec);
      }
    }
  }
  if (orphanedAfterCompaction.length > 0) {
    orphanedAfterCompaction.sort((a, b) => a.createdAt.localeCompare(b.createdAt));
    rows.unshift({
      rowKind: 'earlier-surfaces',
      id: 'earlier-surfaces',
      surfaces: orphanedAfterCompaction,
    });
  }

  // Inline cards without a toolCallId (e.g. legacy slash command inline cards) append cleanly.
  for (const rec of [...[...byTurn.values()].flat(), ...unanchoredCommandCards]) {
    if (emittedSurfaceIds.has(rec.instanceId)) continue;
    const row = surfaceToInlineRow(rec);
    if (row) rows.push(row);
  }

  return rows;
}

export function formatDuration(ms: number | null | undefined): string | null {
  if (!ms || ms < 50) return null;
  const secs = ms / 1000;
  if (secs < 10) return `${secs.toFixed(1)}s`;
  if (secs < 60) return `${Math.round(secs)}s`;
  const mins = Math.floor(secs / 60);
  const rem = Math.round(secs % 60);
  return `${mins}m ${rem}s`;
}

export function formatTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return String(n);
}

export function formatRelativeTime(iso: string): string {
  if (!iso) return '';
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return '';
  const diffSec = Math.max(0, Math.round((Date.now() - ts) / 1000));
  if (diffSec < 60) return 'now';
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h`;
  const days = Math.floor(diffSec / 86400);
  if (days < 7) return `${days}d`;
  return new Date(ts).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

export function makeMonogram(name: string | null | undefined): string {
  const clean = (name || 'Ara').trim();
  const parts = clean.split(/[-_\s/]+/).filter(Boolean);
  if (parts.length >= 2) {
    return (parts[0][0] + parts[1][0]).toUpperCase();
  }
  return clean.slice(0, 2).toUpperCase() || 'AR';
}
