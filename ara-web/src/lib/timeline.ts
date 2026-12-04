import type { IconName } from './icons';
import { extractStructuredDiffs, type ExtractedDiff } from './markdown';
import type { SessionSummary, SurfaceRecord, TranscriptItem } from './types';

export type WorkStepItem =
  | Extract<TranscriptItem, { kind: 'reasoning' }>
  | Extract<TranscriptItem, { kind: 'tool' }>
  | (Extract<TranscriptItem, { kind: 'notice' }> & { category: 'subagent' | 'compaction' });

export interface ToolIntent {
  icon: IconName;
  verb: string;
  target: string | null;
  label: string;
  category: 'read' | 'edit' | 'write' | 'shell' | 'search' | 'surface' | 'code' | 'other';
  isCodeMode: boolean;
}

export interface EditIndexEntry {
  stepId: string;
  path: string;
  added: number;
  removed: number;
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

function truncateMiddle(text: string, max = 48): string {
  const clean = text.trim().replace(/\s+/g, ' ');
  if (clean.length <= max) return clean;
  if (clean.includes('/')) {
    const keep = max - 1;
    return `…${clean.slice(-keep)}`;
  }
  return `${clean.slice(0, max - 1)}…`;
}

function unescapePyLiteral(raw: string): string {
  return raw
    .replaceAll('\\n', '\n')
    .replaceAll('\\t', '\t')
    .replaceAll("\\'", "'")
    .replaceAll('\\"', '"')
    .replaceAll('\\\\', '\\');
}

const surfaceToolVerbs: Record<string, string> = {
  render_surface: 'Render',
  update_surface: 'Update',
  promote_surface: 'Promote',
  arrange_canvas: 'Arrange',
  remove_surface: 'Remove',
  read_canvas: 'Read',
  a2ui_create_surface: 'Render',
  a2ui_update_components: 'Update',
  a2ui_update_data_model: 'Update',
  a2ui_delete_surface: 'Remove',
};

function describeSurfaceTool(name: string, surfaceId: string | null, isCodeMode: boolean): ToolIntent | null {
  if (!Object.hasOwn(surfaceToolVerbs, name)) return null;
  const verb = surfaceToolVerbs[name];
  const target = surfaceId ? truncateMiddle(surfaceId, 44) : null;
  const fallback = name.endsWith('_canvas') ? 'Canvas' : 'surface';
  return { icon: 'layout-dashboard', verb, target, label: verb + ' ' + (target ?? fallback), category: 'surface', isCodeMode };
}

/**
 * Conservatively scan simple top-level Code Mode Python calls (`await read_file(...)`,
 * `edit_file(...)`, `write_file(...)`, `shell(...)`, `a2ui_create_surface(...)`) while
 * skipping comments and string bodies. Falls back to `null` for control flow or
 * dynamic expressions so we never fabricate intent.
 */
function inspectRunCodeLiteral(code: string): ToolIntent | null {
  const trimmed = code.trim();
  if (!trimmed) return null;

  // Strip full-line comments and blank lines; reject control-flow constructs.
  const logicalLines: string[] = [];
  let inTriple: string | null = null;
  for (const rawLine of trimmed.split('\n')) {
    const line = rawLine.trim();
    if (inTriple) {
      if (line.includes(inTriple)) inTriple = null;
      continue;
    }
    if (!line || line.startsWith('#')) continue;
    if (/^(if|for|while|def|class|try|with|async\s+def)\b/.test(line)) {
      return null;
    }
    const tripleStart = line.match(/(?:[rRbBuUfF]{0,2})('''|""")/);
    if (tripleStart) {
      const delim = tripleStart[1];
      const firstIdx = line.indexOf(delim);
      const secondIdx = line.indexOf(delim, firstIdx + 3);
      if (secondIdx === -1) inTriple = delim;
    }
    logicalLines.push(line);
  }

  // Only summarize when the script is a single concise top-level tool call.
  const callRegex =
    /(?:^|(?:[a-zA-Z_]\w*\s*=\s*))(?:await\s+)?(read_file|edit_file|write_file|shell|grep|list_files|file_info|a2ui_create_surface|a2ui_update_components|a2ui_update_data_model|a2ui_delete_surface|render_surface|update_surface|promote_surface|arrange_canvas|remove_surface|read_canvas)\s*\(([\s\S]*)\)\s*$/;
  const singleLineMatch = trimmed.match(callRegex);
  if (!singleLineMatch || logicalLines.length > 3) {
    // Allow multiline triple-quoted string inside a single shell/edit/write call
    if (!singleLineMatch) return null;
  }

  const fnName = singleLineMatch[1];
  const argsSlice = singleLineMatch[2];

  const extractStringArg = (kwNames: string[]): string | null => {
    for (const kw of kwNames) {
      const kwTriple = argsSlice.match(
        new RegExp(`\\b${kw}\\s*=\\s*[rRbBuU]?('''|""")([\\s\\S]*?)\\1`),
      );
      if (kwTriple) return kwTriple[2];
      const kwDouble = argsSlice.match(
        new RegExp(`\\b${kw}\\s*=\\s*[rRbBuU]?"((?:\\\\.|[^"\\\\])*)"`),
      );
      if (kwDouble) return unescapePyLiteral(kwDouble[1]);
      const kwSingle = argsSlice.match(
        new RegExp(`\\b${kw}\\s*=\\s*[rRbBuU]?'((?:\\\\.|[^'\\\\])*)'`),
      );
      if (kwSingle) return unescapePyLiteral(kwSingle[1]);
    }
    const posTriple = argsSlice.match(/^\s*[rRbBuU]?('''|""")([\s\S]*?)\1/);
    if (posTriple) return posTriple[2];
    const posDouble = argsSlice.match(/^\s*[rRbBuU]?"((?:\\.|[^"\\])*)"/);
    if (posDouble) return unescapePyLiteral(posDouble[1]);
    const posSingle = argsSlice.match(/^\s*[rRbBuU]?'((?:\\.|[^'\\])*)'/);
    if (posSingle) return unescapePyLiteral(posSingle[1]);
    return null;
  };

  if (fnName === 'read_file' || fnName === 'file_info') {
    const p = extractStringArg(['path', 'file_path']);
    const target = p ? truncateMiddle(p, 52) : null;
    return {
      icon: 'file-text',
      verb: 'Read',
      target,
      label: target ? `Read ${target}` : 'Read file',
      category: 'read',
      isCodeMode: true,
    };
  }

  if (fnName === 'edit_file') {
    const p = extractStringArg(['path', 'file_path']);
    const target = p ? truncateMiddle(p, 52) : null;
    return {
      icon: 'file-pen-line',
      verb: 'Edit',
      target,
      label: target ? `Edit ${target}` : 'Edit file',
      category: 'edit',
      isCodeMode: true,
    };
  }

  if (fnName === 'write_file') {
    const p = extractStringArg(['path', 'file_path']);
    const target = p ? truncateMiddle(p, 52) : null;
    return {
      icon: 'file-pen-line',
      verb: 'Write',
      target,
      label: target ? `Write ${target}` : 'Write file',
      category: 'write',
      isCodeMode: true,
    };
  }

  if (fnName === 'shell') {
    const cmd = extractStringArg(['command', 'cmd']);
    const firstLine = cmd ? cmd.trim().split('\n', 1)[0] : null;
    const target = firstLine ? truncateMiddle(firstLine, 54) : null;
    return {
      icon: 'terminal',
      verb: 'Run',
      target,
      label: target ? `$ ${target}` : 'Run shell command',
      category: 'shell',
      isCodeMode: true,
    };
  }

  if (fnName === 'grep' || fnName === 'list_files') {
    const q = extractStringArg(['pattern', 'query', 'path']);
    const target = q ? truncateMiddle(q, 48) : null;
    return {
      icon: 'folder-search',
      verb: fnName === 'grep' ? 'Search' : 'List',
      target,
      label: target ? `${fnName === 'grep' ? 'Search' : 'List'} ${target}` : fnName,
      category: 'search',
      isCodeMode: true,
    };
  }

  return describeSurfaceTool(fnName, extractStringArg(['surface_id']), true);
}

export function describeToolIntent(name: string, argsRaw: string): ToolIntent {
  let parsed: Record<string, unknown> | null = null;
  if (argsRaw.trim()) {
    try {
      const obj = JSON.parse(argsRaw);
      if (obj && typeof obj === 'object' && !Array.isArray(obj)) {
        parsed = obj as Record<string, unknown>;
      }
    } catch {
      // partial JSON while streaming
    }
  }

  if (name === 'run_code') {
    const code = typeof parsed?.code === 'string' ? parsed.code : null;
    if (code) {
      const literal = inspectRunCodeLiteral(code);
      if (literal) return literal;
    }
    return {
      icon: 'terminal',
      verb: 'Run Python',
      target: null,
      label: 'Run Python',
      category: 'code',
      isCodeMode: true,
    };
  }

  const pickStr = (keys: string[]): string | null => {
    if (!parsed) return null;
    for (const k of keys) {
      const v = parsed[k];
      if (typeof v === 'string' && v.trim()) return v.trim();
    }
    return null;
  };

  if (name === 'read_file' || name === 'file_info') {
    const p = pickStr(['path', 'file_path']);
    const target = p ? truncateMiddle(p, 52) : null;
    return {
      icon: 'file-text',
      verb: 'Read',
      target,
      label: target ? `Read ${target}` : 'Read file',
      category: 'read',
      isCodeMode: false,
    };
  }

  if (name === 'edit_file') {
    const p = pickStr(['path', 'file_path']);
    const target = p ? truncateMiddle(p, 52) : null;
    return {
      icon: 'file-pen-line',
      verb: 'Edit',
      target,
      label: target ? `Edit ${target}` : 'Edit file',
      category: 'edit',
      isCodeMode: false,
    };
  }

  if (name === 'write_file') {
    const p = pickStr(['path', 'file_path']);
    const target = p ? truncateMiddle(p, 52) : null;
    return {
      icon: 'file-pen-line',
      verb: 'Write',
      target,
      label: target ? `Write ${target}` : 'Write file',
      category: 'write',
      isCodeMode: false,
    };
  }

  if (name === 'shell') {
    const cmd = pickStr(['command', 'cmd']);
    const first = cmd ? cmd.split('\n', 1)[0] : null;
    const target = first ? truncateMiddle(first, 54) : null;
    return {
      icon: 'terminal',
      verb: 'Run',
      target,
      label: target ? `$ ${target}` : 'Run shell',
      category: 'shell',
      isCodeMode: false,
    };
  }

  if (name === 'grep' || name === 'list_files' || name === 'glob') {
    const q = pickStr(['pattern', 'query', 'path']);
    const target = q ? truncateMiddle(q, 48) : null;
    return {
      icon: 'folder-search',
      verb: name === 'grep' ? 'Search' : 'List',
      target,
      label: target ? `${name === 'grep' ? 'Search' : 'List'} ${target}` : name,
      category: 'search',
      isCodeMode: false,
    };
  }

  if (name === 'browser_cdp' || name.includes('web') || name.includes('fetch')) {
    const u = pickStr(['url', 'query', 'action']);
    const target = u ? truncateMiddle(u, 48) : null;
    return {
      icon: 'globe',
      verb: name,
      target,
      label: target ? `${name} · ${target}` : name,
      category: 'other',
      isCodeMode: false,
    };
  }

  const surfaceTool = describeSurfaceTool(name, pickStr(['surface_id']), false);
  if (surfaceTool) return surfaceTool;

  const fallback = pickStr(['path', 'file_path', 'command', 'pattern', 'query', 'url']);
  const target = fallback ? truncateMiddle(fallback, 48) : null;
  return {
    icon: 'wrench',
    verb: name,
    target,
    label: target ? `${name} · ${target}` : name,
    category: 'other',
    isCodeMode: false,
  };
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
      const intent = describeToolIntent(step.name, step.argsRaw);
      const diffs = extractStructuredDiffs(step.name, step.argsRaw, step.result);
      const diff = diffs.length === 1 ? diffs[0] : null;
      toolSteps.push({ step, intent, diff });

      if (step.status === 'running') {
        runningCount++;
        liveText = intent.label;
      } else if (step.status === 'error') {
        errorCount++;
      }

      for (const d of diffs) {
        diffAdded += d.added;
        diffRemoved += d.removed;
        edits.push({
          stepId: step.id,
          path: d.path,
          added: d.added,
          removed: d.removed,
          proposed: d.proposed,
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
    const reads = toolSteps.filter((t) => t.intent.category === 'read').length;
    const searches = toolSteps.filter((t) => t.intent.category === 'search').length;
    const shells = toolSteps.filter((t) => t.intent.category === 'shell').length;
    const editOps = toolSteps.filter(
      (t) => t.intent.category === 'edit' || t.intent.category === 'write',
    ).length;

    const parts: string[] = [];
    if (toolCount <= 4) {
      if (reads > 0) parts.push(`Read ${reads} file${reads === 1 ? '' : 's'}`);
      if (searches > 0) parts.push(`Searched ${searches}×`);
      if (editOps > 0) parts.push(`Edited ${editOps} file${editOps === 1 ? '' : 's'}`);
      if (shells > 0) {
        const lastShell = [...toolSteps].reverse().find((t) => t.intent.category === 'shell');
        parts.push(shells === 1 && lastShell?.intent.target ? `Ran ${truncateMiddle(lastShell.intent.target, 28)}` : `Ran ${shells} commands`);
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

export interface SessionGroup {
  label: string;
  sessions: SessionSummary[];
}

export function groupSessionsByRecency(sessions: SessionSummary[]): SessionGroup[] {
  const now = new Date();
  const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const startYesterday = startToday - 86_400_000;
  const startWeek = startToday - 7 * 86_400_000;

  const buckets: Record<string, SessionSummary[]> = {
    Today: [],
    Yesterday: [],
    'Previous 7 days': [],
    Older: [],
  };

  for (const s of sessions) {
    const ts = Date.parse(s.updated_at || s.created_at || '');
    if (Number.isNaN(ts) || ts >= startToday) buckets.Today.push(s);
    else if (ts >= startYesterday) buckets.Yesterday.push(s);
    else if (ts >= startWeek) buckets['Previous 7 days'].push(s);
    else buckets.Older.push(s);
  }

  return Object.entries(buckets)
    .filter(([, list]) => list.length > 0)
    .map(([label, list]) => ({ label, sessions: list }));
}

export function makeMonogram(name: string | null | undefined): string {
  const clean = (name || 'Ara').trim();
  const parts = clean.split(/[-_\s/]+/).filter(Boolean);
  if (parts.length >= 2) {
    return (parts[0][0] + parts[1][0]).toUpperCase();
  }
  return clean.slice(0, 2).toUpperCase() || 'AR';
}

/**
 * Safari fallback for `<dialog closedby="any">`: closes the dialog only when both
 * pointerdown and pointerup occur outside the dialog bounding box (prevents drag-select closes).
 */
export function attachBackdropLightDismiss(dialog: HTMLDialogElement): () => void {
  if ('closedBy' in HTMLDialogElement.prototype) {
    return () => {};
  }
  let startedOutside = false;

  const isOutside = (ev: PointerEvent) => {
    const rect = dialog.getBoundingClientRect();
    return (
      ev.clientX < rect.left ||
      ev.clientX > rect.right ||
      ev.clientY < rect.top ||
      ev.clientY > rect.bottom
    );
  };

  const onDown = (ev: PointerEvent) => {
    startedOutside = ev.target === dialog && isOutside(ev);
  };
  const onUp = (ev: PointerEvent) => {
    if (startedOutside && ev.target === dialog && isOutside(ev)) {
      dialog.close();
    }
    startedOutside = false;
  };

  dialog.addEventListener('pointerdown', onDown);
  dialog.addEventListener('pointerup', onUp);
  return () => {
    dialog.removeEventListener('pointerdown', onDown);
    dialog.removeEventListener('pointerup', onUp);
  };
}
