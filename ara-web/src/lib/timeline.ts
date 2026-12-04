import type { IconName } from './icons';
import type { DiffLine, ExtractedDiff } from './markdown';
import type { SessionSummary, SurfaceRecord, TranscriptItem } from './types';

export type { DiffLine, ExtractedDiff };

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

const EDIT_TOOL_NAMES = new Set([
  'edit_file',
  'write_file',
  'patch_file',
  'apply_patch',
  'multi_edit',
  'str_replace',
  'str_replace_editor',
  'replace_in_file',
]);

function splitPreservingContent(text: string): string[] {
  if (!text) return [];
  const normalized = text.endsWith('\n') ? text.slice(0, -1) : text;
  return normalized.length === 0 ? [''] : normalized.split('\n');
}

/**
 * Normalize a unified-diff file header path: strip timestamps after a tab,
 * surrounding quotes, and git's default (`a/`, `b/`) or mnemonic
 * (`i/` index, `w/` worktree, `c/` commit, `o/` object) prefixes.
 */
export function cleanDiffPath(raw: string): string {
  const trimmed = raw.trim().split('\t')[0].replace(/^["']|["']$/g, '');
  return trimmed.replace(/^[abciow]\//, '');
}

/**
 * Return true when an edit tool's output explicitly reports an error or that no
 * file changes were written, so failed retries are not counted as applied edits.
 */
export function editCallDidNotApply(result: string | null): boolean {
  if (!result) return false;
  const trimmed = result.trimStart();
  if (
    trimmed.startsWith('Error:') ||
    trimmed.startsWith('ToolError:') ||
    trimmed.startsWith('Denied:') ||
    trimmed.startsWith('Cancelled')
  ) {
    return true;
  }
  return /\bno changes were written\b|\bno changes made\b/i.test(result);
}

/** Extract literal `edit_file(...)` call arguments without interpreting Python. */
function codeModeEditCalls(
  argsRaw: string,
): Array<{ path: string; replacements: Array<{ old_text: string; new_text: string }> }> {
  let code: unknown;
  try {
    code = JSON.parse(argsRaw)?.code;
  } catch {
    return [];
  }
  if (typeof code !== 'string' || !code.includes('edit_file')) return [];

  // Consume comments and string literals as whole tokens so code samples inside
  // replacement text or comments cannot be mistaken for `edit_file(...)` calls.
  const all = [
    ...code.matchAll(
      /#[^\n]*|([rRuU]?)("""|'''|"|')((?:\\[\s\S]|(?!\2)[^\\])*?)\2|[A-Za-z_]\w*|[^\s]/g,
    ),
  ];
  const literal = (token: RegExpMatchArray | undefined) => {
    if (token?.[3] === undefined) return undefined;
    if (token[1].toLowerCase() === 'r') return token[3];
    const escapes: Record<string, string> = {
      n: '\n',
      r: '\r',
      t: '\t',
      '\\': '\\',
      "'": "'",
      '"': '"',
    };
    return token[3].replace(/\\([nrt\\'"])/g, (_, key: string) => escapes[key]);
  };

  const byPath = new Map<string, Array<{ old_text: string; new_text: string }>>();
  for (let pos = 0; pos < all.length - 1; pos++) {
    if (all[pos][0] !== 'edit_file' || all[pos + 1][0] !== '(') continue;
    let depth = 0;
    let end = -1;
    for (let j = pos + 1; j < all.length; j++) {
      const ch = all[j][0];
      if (ch === '(') depth++;
      else if (ch === ')' && --depth === 0) {
        end = j;
        break;
      }
    }
    if (end < 0) continue;
    const tokens = all.slice(pos + 2, end);
    pos = end;

    let path = tokens[1]?.[0] === ',' ? literal(tokens[0]) : undefined;
    const replacements: Array<{ old_text: string; new_text: string }> = [];
    let oldText: string | undefined;
    let newText: string | undefined;
    for (let i = 0; i < tokens.length - 2; i++) {
      const key = literal(tokens[i]) ?? tokens[i][0];
      if (tokens[i + 1][0] !== '=' && tokens[i + 1][0] !== ':') continue;
      const next = tokens[i + 3]?.[0];
      if (next !== undefined && next !== ',' && next !== '}') continue;
      const value = literal(tokens[i + 2]);
      if (value === undefined) continue;
      if (key === 'path' || key === 'file_path') path = value;
      if (key === 'old_text' || key === 'old_string') oldText = value;
      if (key === 'new_text' || key === 'new_string') newText = value;
      if (oldText !== undefined && newText !== undefined) {
        replacements.push({ old_text: oldText, new_text: newText });
        oldText = newText = undefined;
      }
    }
    if (path && replacements.length) {
      const existing = byPath.get(path);
      if (existing) existing.push(...replacements);
      else byPath.set(path, replacements);
    }
  }
  return Array.from(byPath, ([path, replacements]) => ({ path, replacements }));
}

function looksLikeUnifiedDiff(text: string): boolean {
  const lines = text.split('\n', 50);
  let hasMinus = false;
  let hasPlus = false;
  let hasHunk = false;
  for (const line of lines) {
    if (line.startsWith('--- ')) hasMinus = true;
    else if (line.startsWith('+++ ')) hasPlus = true;
    else if (line.startsWith('@@ ')) hasHunk = true;
  }
  return (hasMinus && hasPlus) || hasHunk;
}

function parseSingleUnifiedDiff(rawLines: string[], argsRaw: string): ExtractedDiff | null {
  let oldPath = '';
  let newPath = '';
  let added = 0;
  let removed = 0;
  let inHunk = false;
  let sawDiffStructure = false;
  let oldCursor: number | null = null;
  let newCursor: number | null = null;
  let oldRemaining: number | null = null;
  let newRemaining: number | null = null;
  let hasLineNumbers = false;
  const lines: DiffLine[] = [];

  for (const line of rawLines) {
    if (line.startsWith('diff --git ')) {
      inHunk = false;
      lines.push({ kind: 'header', text: line });
      continue;
    }
    if (line.startsWith('--- ')) {
      inHunk = false;
      sawDiffStructure = true;
      const p = cleanDiffPath(line.slice(4));
      if (p && p !== '/dev/null') oldPath = p;
      lines.push({ kind: 'header', text: line });
      continue;
    }
    if (line.startsWith('+++ ')) {
      inHunk = false;
      sawDiffStructure = true;
      const p = cleanDiffPath(line.slice(4));
      if (p && p !== '/dev/null') newPath = p;
      lines.push({ kind: 'header', text: line });
      continue;
    }
    if (line.startsWith('@@')) {
      inHunk = true;
      sawDiffStructure = true;
      const match = line.match(/^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@/);
      if (match) {
        oldCursor = Number(match[1]);
        oldRemaining = match[2] !== undefined ? Number(match[2]) : 1;
        newCursor = Number(match[3]);
        newRemaining = match[4] !== undefined ? Number(match[4]) : 1;
        hasLineNumbers = true;
      } else {
        oldCursor = null;
        newCursor = null;
        oldRemaining = null;
        newRemaining = null;
      }
      lines.push({ kind: 'hunk', text: line });
      continue;
    }

    if (inHunk && oldRemaining === 0 && newRemaining === 0 && !line.startsWith('\\')) {
      inHunk = false;
    }

    if (inHunk && line.startsWith('+')) {
      added++;
      lines.push({ kind: 'add', text: line, oldLine: null, newLine: newCursor });
      if (newCursor !== null) newCursor++;
      if (newRemaining !== null && newRemaining > 0) newRemaining--;
    } else if (inHunk && line.startsWith('-')) {
      removed++;
      lines.push({ kind: 'del', text: line, oldLine: oldCursor, newLine: null });
      if (oldCursor !== null) oldCursor++;
      if (oldRemaining !== null && oldRemaining > 0) oldRemaining--;
    } else if (inHunk && line.startsWith('\\')) {
      lines.push({ kind: 'context', text: line, oldLine: null, newLine: null });
    } else if (inHunk && (line.startsWith(' ') || line === '')) {
      lines.push({
        kind: 'context',
        text: line,
        oldLine: oldCursor,
        newLine: newCursor,
      });
      if (oldCursor !== null) oldCursor++;
      if (newCursor !== null) newCursor++;
      if (oldRemaining !== null && oldRemaining > 0) oldRemaining--;
      if (newRemaining !== null && newRemaining > 0) newRemaining--;
    } else {
      inHunk = false;
      lines.push({
        kind: 'context',
        text: line,
        oldLine: null,
        newLine: null,
      });
    }
  }

  if (!sawDiffStructure) return null;

  let fallbackPath = 'patch';
  if (!newPath && !oldPath && argsRaw.trim()) {
    try {
      const parsed = JSON.parse(argsRaw) as Record<string, unknown>;
      const candidate = parsed.path ?? parsed.file_path;
      if (typeof candidate === 'string' && candidate.trim()) fallbackPath = candidate.trim();
    } catch {
      // ignore
    }
  }

  const displayPath =
    oldPath && newPath && oldPath !== newPath
      ? `${oldPath} → ${newPath}`
      : newPath || oldPath || fallbackPath;

  return {
    path: displayPath,
    proposed: false,
    added,
    removed,
    hasLineNumbers,
    lines,
  };
}

export function parseUnifiedDiffs(text: string, argsRaw = ''): ExtractedDiff[] {
  const rawLines = text.split('\n');
  const sections: string[][] = [];
  let current: string[] = [];
  let sawMinus = false;
  let sawPlus = false;
  let sawHunk = false;

  for (const line of rawLines) {
    const isGitHeader = line.startsWith('diff --git ');
    const isNewFileMinus = line.startsWith('--- ') && (sawHunk || (sawMinus && sawPlus));
    if ((isGitHeader && current.length > 0) || isNewFileMinus) {
      sections.push(current);
      current = [];
      sawMinus = false;
      sawPlus = false;
      sawHunk = false;
    }
    if (line.startsWith('--- ')) sawMinus = true;
    if (line.startsWith('+++ ')) sawPlus = true;
    if (line.startsWith('@@')) sawHunk = true;
    current.push(line);
  }
  if (current.length > 0) sections.push(current);

  const out: ExtractedDiff[] = [];
  for (const section of sections) {
    const parsed = parseSingleUnifiedDiff(section, sections.length === 1 ? argsRaw : '');
    if (parsed) out.push(parsed);
  }
  return out;
}

const MAX_LCS_CELLS = 250_000;

/**
 * Compute a minimal line-wise diff between `oldLines` and `newLines`:
 * trims identical prefix/suffix context first, then runs an LCS diff on the
 * changed interior so unchanged context lines are emitted as `context` rather
 * than counted as deletions and re-additions.
 */
export function computeLineDiff(
  oldLines: string[],
  newLines: string[],
): { lines: DiffLine[]; added: number; removed: number } {
  const oldLen = oldLines.length;
  const newLen = newLines.length;

  let prefix = 0;
  while (prefix < oldLen && prefix < newLen && oldLines[prefix] === newLines[prefix]) {
    prefix++;
  }

  let suffix = 0;
  while (
    suffix < oldLen - prefix &&
    suffix < newLen - prefix &&
    oldLines[oldLen - 1 - suffix] === newLines[newLen - 1 - suffix]
  ) {
    suffix++;
  }

  const lines: DiffLine[] = [];
  let added = 0;
  let removed = 0;

  for (let i = 0; i < prefix; i++) {
    lines.push({ kind: 'context', text: ` ${oldLines[i]}` });
  }

  const oldMid = oldLines.slice(prefix, oldLen - suffix);
  const newMid = newLines.slice(prefix, newLen - suffix);
  const m = oldMid.length;
  const n = newMid.length;

  if (m === 0) {
    for (const line of newMid) {
      added++;
      lines.push({ kind: 'add', text: `+${line}` });
    }
  } else if (n === 0) {
    for (const line of oldMid) {
      removed++;
      lines.push({ kind: 'del', text: `-${line}` });
    }
  } else if (m * n <= MAX_LCS_CELLS) {
    const stride = n + 1;
    const dp = new Int32Array((m + 1) * stride);
    for (let i = m - 1; i >= 0; i--) {
      const rowOff = i * stride;
      const nextRowOff = (i + 1) * stride;
      for (let j = n - 1; j >= 0; j--) {
        if (oldMid[i] === newMid[j]) {
          dp[rowOff + j] = dp[nextRowOff + j + 1] + 1;
        } else {
          const down = dp[nextRowOff + j];
          const right = dp[rowOff + j + 1];
          dp[rowOff + j] = down >= right ? down : right;
        }
      }
    }

    let i = 0;
    let j = 0;
    while (i < m && j < n) {
      if (oldMid[i] === newMid[j]) {
        lines.push({ kind: 'context', text: ` ${oldMid[i]}` });
        i++;
        j++;
      } else if (dp[(i + 1) * stride + j] >= dp[i * stride + (j + 1)]) {
        removed++;
        lines.push({ kind: 'del', text: `-${oldMid[i]}` });
        i++;
      } else {
        added++;
        lines.push({ kind: 'add', text: `+${newMid[j]}` });
        j++;
      }
    }
    while (i < m) {
      removed++;
      lines.push({ kind: 'del', text: `-${oldMid[i]}` });
      i++;
    }
    while (j < n) {
      added++;
      lines.push({ kind: 'add', text: `+${newMid[j]}` });
      j++;
    }
  } else {
    for (const line of oldMid) {
      removed++;
      lines.push({ kind: 'del', text: `-${line}` });
    }
    for (const line of newMid) {
      added++;
      lines.push({ kind: 'add', text: `+${line}` });
    }
  }

  for (let i = oldLen - suffix; i < oldLen; i++) {
    lines.push({ kind: 'context', text: ` ${oldLines[i]}` });
  }

  return { lines, added, removed };
}

const DECLARATION_LINE_RE =
  /^(?:export\s+(?:default\s+)?)?(?:async\s+)?(?:def|class|function|interface|type|enum|struct|impl|trait|fn|func|pub\s+(?:async\s+)?fn|const|let|var)\s+[A-Za-z_$][\w$.]*|^(?:#{1,6}\s+\S)/;

function truncateEnd(text: string, max = 44): string {
  const clean = text.trim().replace(/\s+/g, ' ');
  if (clean.length <= max) return clean;
  return `${clean.slice(0, max - 1)}…`;
}

/** Extract a concise distinguishing hint (enclosing symbol, hunk context, or first changed line). */
export function extractDiffDetail(diff: ExtractedDiff): string | undefined {
  let nearestDecl: string | null = null;
  let firstChanged: string | null = null;

  for (const line of diff.lines) {
    if (line.kind === 'header') continue;
    if (line.kind === 'hunk') {
      const m = line.text.match(/^@@[^@]*@@\s+(.+)$/);
      if (m?.[1]?.trim()) {
        return truncateEnd(m[1], 44);
      }
      continue;
    }
    const content = line.text.length > 0 && (line.text[0] === '+' || line.text[0] === '-' || line.text[0] === ' ')
      ? line.text.slice(1).trim()
      : line.text.trim();
    if (!content) continue;

    if (line.kind === 'context') {
      if (firstChanged === null && DECLARATION_LINE_RE.test(content)) {
        nearestDecl = content;
      }
    } else if (line.kind === 'add' || line.kind === 'del') {
      if (firstChanged === null) {
        firstChanged = content;
        if (nearestDecl) return truncateEnd(nearestDecl, 44);
        if (DECLARATION_LINE_RE.test(content)) return truncateEnd(content, 44);
      }
    }
  }

  const candidate = nearestDecl ?? firstChanged;
  return candidate ? truncateEnd(candidate, 44) : undefined;
}

function synthesizeEditDiff(argsRaw: string, proposed: boolean): ExtractedDiff | null {
  try {
    const parsed = JSON.parse(argsRaw) as Record<string, unknown>;
    const path = String(parsed.path ?? parsed.file_path ?? 'file').trim() || 'file';

    const pairs: Array<{ oldStr: string; newStr: string }> = [];
    const directOld =
      typeof parsed.old_string === 'string'
        ? parsed.old_string
        : typeof parsed.old_text === 'string'
          ? parsed.old_text
          : null;
    const directNew =
      typeof parsed.new_string === 'string'
        ? parsed.new_string
        : typeof parsed.new_text === 'string'
          ? parsed.new_text
          : null;

    if (directOld !== null && directNew !== null) {
      pairs.push({ oldStr: directOld, newStr: directNew });
    }

    const batch = parsed.replacements ?? parsed.edits;
    if (Array.isArray(batch)) {
      for (const entry of batch) {
        if (!entry || typeof entry !== 'object') continue;
        const e = entry as Record<string, unknown>;
        const o =
          typeof e.old_string === 'string'
            ? e.old_string
            : typeof e.old_text === 'string'
              ? e.old_text
              : typeof e.target === 'string'
                ? e.target
                : null;
        const n =
          typeof e.new_string === 'string'
            ? e.new_string
            : typeof e.new_text === 'string'
              ? e.new_text
              : typeof e.replacement === 'string'
                ? e.replacement
                : null;
        if (o !== null && n !== null) {
          pairs.push({ oldStr: o, newStr: n });
        }
      }
    }

    if (pairs.length === 0) return null;

    const lines: DiffLine[] = [];
    let added = 0;
    let removed = 0;

    pairs.forEach((pair, idx) => {
      if (pairs.length > 1) {
        lines.push({ kind: 'hunk', text: `@@ replacement ${idx + 1} of ${pairs.length} @@` });
      }
      const chunk = computeLineDiff(
        splitPreservingContent(pair.oldStr),
        splitPreservingContent(pair.newStr),
      );
      added += chunk.added;
      removed += chunk.removed;
      lines.push(...chunk.lines);
    });

    return {
      path,
      proposed,
      added,
      removed,
      hasLineNumbers: false,
      lines,
    };
  } catch {
    return null;
  }
}

/**
 * Extract structured diffs for actual file-editing tools (`edit_file`, `patch_file`,
 * `run_code` calling `edit_file(...)`, etc.). Read-only or shell commands (such as
 * `git diff` in `shell`) and failed no-op edit attempts never produce edit entries.
 */
export function extractStructuredDiffs(
  toolName: string,
  argsRaw: string,
  result: string | null,
  status?: 'running' | 'done' | 'error',
): ExtractedDiff[] {
  if (editCallDidNotApply(result)) return [];

  // Only edits that have not yet been applied (running/pending approval, error, or no result)
  // are labelled as proposed.
  const isProposed = status === 'running' || status === 'error' || result === null;

  if (EDIT_TOOL_NAMES.has(toolName)) {
    if (result && looksLikeUnifiedDiff(result)) {
      return parseUnifiedDiffs(result, argsRaw);
    }
    if (argsRaw.trim()) {
      const diff = synthesizeEditDiff(argsRaw, isProposed);
      return diff ? [diff] : [];
    }
    return [];
  }

  if (toolName === 'run_code') {
    const editCalls = codeModeEditCalls(argsRaw);
    if (editCalls.length === 0) {
      const intent = describeToolIntent(toolName, argsRaw);
      if (
        (intent.category === 'edit' || intent.category === 'write') &&
        result &&
        looksLikeUnifiedDiff(result)
      ) {
        return parseUnifiedDiffs(result, argsRaw);
      }
      return [];
    }
    if (result && looksLikeUnifiedDiff(result)) {
      return parseUnifiedDiffs(result, argsRaw);
    }
    const out: ExtractedDiff[] = [];
    for (const args of editCalls) {
      const diff = synthesizeEditDiff(JSON.stringify(args), isProposed);
      if (diff) out.push(diff);
    }
    return out;
  }

  return [];
}

/**
 * Extract one structured diff (returns null for multi-file batches so callers
 * fall back to the full script while `extractStructuredDiffs` still indexes
 * every changed file).
 */
export function extractStructuredDiff(
  toolName: string,
  argsRaw: string,
  result: string | null,
  status?: 'running' | 'done' | 'error',
): ExtractedDiff | null {
  const diffs = extractStructuredDiffs(toolName, argsRaw, result, status);
  return diffs.length === 1 ? diffs[0] : null;
}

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
      const diffs =
        step.status === 'error'
          ? []
          : extractStructuredDiffs(step.name, step.argsRaw, step.result, step.status);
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
          detail: extractDiffDetail(d),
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
        (t) => t.step.status !== 'error' && !editCallDidNotApply(t.step.result),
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

export const REVEAL_STEP_EVENT = 'ara:reveal-step';

/**
 * Expand a target edit `<details class="tool-row">` (plus any enclosing collapsed work group)
 * and scroll its diff cleanly into view, respecting `prefers-reduced-motion` and re-aligning
 * once the CSS `details::details-content` transition finishes.
 */
export function revealEditStep(stepId: string, root: ParentNode = document): boolean {
  if (typeof document === 'undefined' || typeof window === 'undefined') return false;
  const selector = `[data-step-id="${CSS.escape(stepId)}"]`;
  const target = root.querySelector<HTMLElement>(selector);
  if (!target) return false;

  const parentWork = target.closest('details.work-details');
  if (parentWork instanceof HTMLDetailsElement && !parentWork.open) {
    parentWork.open = true;
  }
  if (target instanceof HTMLDetailsElement) {
    target.dispatchEvent(new CustomEvent(REVEAL_STEP_EVENT));
    target.open = true;
  }

  const reducedMotion =
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const behavior: ScrollBehavior = reducedMotion ? 'auto' : 'smooth';

  let cancelled = false;
  let settleTimer: number | null = null;
  const cleanup = () => {
    if (settleTimer !== null) {
      window.clearTimeout(settleTimer);
      settleTimer = null;
    }
    window.removeEventListener('wheel', cancel);
    window.removeEventListener('touchstart', cancel);
    window.removeEventListener('pointerdown', cancel);
  };
  const cancel = () => {
    cancelled = true;
    cleanup();
  };
  window.addEventListener('wheel', cancel, { passive: true, once: true });
  window.addEventListener('touchstart', cancel, { passive: true, once: true });
  window.addEventListener('pointerdown', cancel, { passive: true, once: true });

  requestAnimationFrame(() => {
    if (cancelled || !target.isConnected) {
      cleanup();
      return;
    }
    target.scrollIntoView({ behavior, block: 'start' });

    const settleMs = reducedMotion ? 110 : 240;
    settleTimer = window.setTimeout(() => {
      if (!cancelled && target.isConnected) {
        const diffEl = target.querySelector<HTMLElement>('.diff-card') ?? target;
        const viewport = target.closest<HTMLElement>('.timeline-viewport');
        if (viewport) {
          const vpRect = viewport.getBoundingClientRect();
          const targetRect = target.getBoundingClientRect();
          const diffRect = diffEl.getBoundingClientRect();
          if (diffRect.bottom > vpRect.bottom || targetRect.top < vpRect.top) {
            target.scrollIntoView({ behavior, block: 'start' });
          }
        } else {
          target.scrollIntoView({ behavior, block: 'start' });
        }
      }
      cleanup();
    }, settleMs);
  });

  return true;
}
