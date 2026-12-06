import type { DiffLine, ExtractedDiff } from './markdown';
import { describeToolIntent, type ToolIntent } from './toolIntent';

export type { DiffLine, ExtractedDiff };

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
  intent?: ToolIntent,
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
      const resolvedIntent = intent ?? describeToolIntent(toolName, argsRaw);
      if (
        (resolvedIntent.category === 'edit' || resolvedIntent.category === 'write') &&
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
