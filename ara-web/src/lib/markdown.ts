import { recordRender, renderStart, scheduleFirstPaint } from './client-perf';
import { marked } from 'marked';
import { highlightCodeElement } from './highlight';
import { ICONS } from './icons';

const ALLOWED_ELEMENTS = [
  'a',
  'blockquote',
  'br',
  'code',
  'del',
  'em',
  'h1',
  'h2',
  'h3',
  'h4',
  'h5',
  'h6',
  'hr',
  'li',
  'ol',
  'p',
  'pre',
  'strong',
  'table',
  'tbody',
  'td',
  'th',
  'thead',
  'tr',
  'ul',
];

const ALLOWED_ATTRIBUTES = ['href', 'title', 'class', 'rel', 'target', 'tabindex', 'role'];

const renderer = new marked.Renderer();
renderer.link = function ({ href, title, tokens }) {
  const text = this.parser.parseInline(tokens);
  // Fragment links would clobber the app's `#/p/.../t/...` hash route, so they render as text too.
  const safeHref = href && /^(https?:|mailto:)/i.test(href.trim()) ? href.trim() : '';
  if (!safeHref) return text;
  const titleAttr = title ? ` title="${escapeAttr(title)}"` : '';
  const external = /^https?:/i.test(safeHref)
    ? ' target="_blank" rel="noopener noreferrer"'
    : '';
  return `<a href="${escapeAttr(safeHref)}"${titleAttr}${external}>${text}</a>`;
};
renderer.code = function ({ text, lang }) {
  const safeLang = (lang || '').replace(/[^a-z0-9_+-]/gi, '');
  const cls = safeLang ? ` class="language-${safeLang}"` : '';
  return `<pre role="region" tabindex="0"><code${cls}>${escapeHtml(text)}</code></pre>`;
};

marked.use({
  gfm: true,
  breaks: true,
  renderer,
});

function escapeHtml(raw: string): string {
  return raw
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;');
}

function escapeAttr(raw: string): string {
  return escapeHtml(raw).replaceAll('"', '&quot;').replaceAll("'", '&#39;');
}

export function renderMarkdownToHtml(markdown: string): string {
  if (!markdown) return '';
  const rendered = marked.parse(markdown, { async: false });
  return typeof rendered === 'string' ? rendered : '';
}

type DOMPurifyModule = typeof import('dompurify');
let domPurifyPromise: Promise<DOMPurifyModule['default']> | null = null;

function loadDOMPurify(): Promise<DOMPurifyModule['default']> {
  domPurifyPromise ??= import('dompurify').then(
    (mod) => mod.default ?? (mod as unknown as DOMPurifyModule['default']),
  );
  return domPurifyPromise;
}

type ElementWithSetHTML = HTMLElement & {
  setHTML?: (
    html: string,
    options?: { sanitizer?: { elements: string[]; attributes: string[] } },
  ) => void;
};

function makeSvgIcon(iconHtml: string, size = 14): SVGSVGElement {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('width', String(size));
  svg.setAttribute('height', String(size));
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.75');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('aria-hidden', 'true');
  svg.innerHTML = iconHtml;
  return svg;
}

/**
 * Enhance sanitized `<pre>` blocks with a T3-Code-style header strip
 * (language badge + accessible Copy button) once content has settled.
 */
function enhanceSettledBlocks(root: HTMLElement, onCopied?: (msg: string) => void): void {
  const pres = Array.from(root.querySelectorAll('pre'));
  for (const pre of pres) {
    if (!pre.hasAttribute('aria-label')) {
      pre.setAttribute('aria-label', 'Code block');
    }
    if (pre.parentElement?.classList.contains('code-block')) continue;

    const codeEl = pre.querySelector('code');
    const langMatch = codeEl?.className.match(/language-([a-z0-9_+-]+)/i);
    const langLabel = langMatch ? langMatch[1].toLowerCase() : 'text';

    if (codeEl instanceof HTMLElement && langLabel !== 'text') {
      highlightCodeElement(codeEl, langLabel);
    }

    const wrapper = document.createElement('div');
    wrapper.className = 'code-block';

    const head = document.createElement('div');
    head.className = 'code-head';

    const langSpan = document.createElement('span');
    langSpan.className = 'code-lang';
    langSpan.textContent = langLabel;

    const copyBtn = document.createElement('button');
    copyBtn.type = 'button';
    copyBtn.className = 'icon-btn code-copy-btn';
    copyBtn.setAttribute('aria-label', `Copy ${langLabel} code`);
    copyBtn.title = 'Copy code';
    copyBtn.append(makeSvgIcon(ICONS.copy, 13));

    let resetTimer: number | null = null;
    copyBtn.addEventListener('click', () => {
      const text = codeEl?.textContent ?? pre.textContent ?? '';
      if (!navigator.clipboard?.writeText) return;
      void navigator.clipboard.writeText(text).then(() => {
        copyBtn.replaceChildren(makeSvgIcon(ICONS.check, 13));
        copyBtn.dataset.copied = 'true';
        onCopied?.('Code copied to clipboard');
        if (resetTimer !== null) window.clearTimeout(resetTimer);
        resetTimer = window.setTimeout(() => {
          copyBtn.replaceChildren(makeSvgIcon(ICONS.copy, 13));
          delete copyBtn.dataset.copied;
          resetTimer = null;
        }, 1500);
      });
    });

    head.append(langSpan, copyBtn);
    pre.replaceWith(wrapper);
    wrapper.append(head, pre);
  }

  // Wrap tables in a horizontally scrollable named region so wide tables never widen the page.
  const tables = Array.from(root.querySelectorAll('table'));
  for (const table of tables) {
    if (table.parentElement?.classList.contains('md-table-wrap')) continue;
    const wrap = document.createElement('div');
    wrap.className = 'md-table-wrap';
    wrap.setAttribute('role', 'region');
    wrap.setAttribute('aria-label', 'Table');
    wrap.tabIndex = 0;
    table.replaceWith(wrap);
    wrap.append(table);
  }
}

export async function safeSetHTML(
  el: HTMLElement,
  html: string,
  shouldCommit?: () => boolean,
): Promise<boolean> {
  const target = el as ElementWithSetHTML;
  if ('setHTML' in Element.prototype && typeof target.setHTML === 'function') {
    if (shouldCommit && !shouldCommit()) return false;
    target.setHTML(html, {
      sanitizer: {
        elements: ALLOWED_ELEMENTS,
        attributes: ALLOWED_ATTRIBUTES,
      },
    });
    for (const pre of el.querySelectorAll('pre')) {
      if (!pre.hasAttribute('aria-label')) pre.setAttribute('aria-label', 'Code snippet');
    }
    return true;
  }

  const DOMPurify = await loadDOMPurify();
  if (shouldCommit && !shouldCommit()) return false;
  el.innerHTML = DOMPurify.sanitize(html, {
    ALLOWED_TAGS: [...ALLOWED_ELEMENTS, '#text'],
    ALLOWED_ATTR: ALLOWED_ATTRIBUTES,
    ALLOW_ARIA_ATTR: false,
    ALLOW_DATA_ATTR: false,
    KEEP_CONTENT: false,
  });
  for (const pre of el.querySelectorAll('pre')) {
    if (!pre.hasAttribute('aria-label')) pre.setAttribute('aria-label', 'Code snippet');
  }
  return true;
}

export interface SafeMarkdownParam {
  text: string;
  done?: boolean;
  perfRunId?: string;
  onCopied?: (message: string) => void;
}

/**
 * Svelte action that renders sanitized Markdown with animation-frame coalescing
 * during streaming and attaches code-block copy controls once settled.
 */
export function safeMarkdown(node: HTMLElement, param: string | SafeMarkdownParam) {
  let destroyed = false;
  let generation = 0;
  let rafId: number | null = null;
  let current: SafeMarkdownParam =
    typeof param === 'string' ? { text: param, done: true } : param;
  let lastRenderedText: string | null = null;
  let lastRenderedDone = false;

  function flush() {
    rafId = null;
    if (destroyed) return;
    const { text, done = true, onCopied, perfRunId } = current;
    if (text === lastRenderedText && done === lastRenderedDone) return;
    lastRenderedText = text;
    lastRenderedDone = done;

    const token = ++generation;
    const started = perfRunId ? renderStart(perfRunId) : -1;
    const html = renderMarkdownToHtml(text);
    recordRender('markdown', started);
    void safeSetHTML(node, html, () => !destroyed && token === generation).then((committed) => {
      if (!committed || destroyed || token !== generation) return;
      if (started >= 0 && perfRunId && node.textContent?.trim()) {
        scheduleFirstPaint(perfRunId, node, () => !destroyed && token === generation);
      }
      if (done) {
        enhanceSettledBlocks(node, onCopied);
      }
    });
  }

  function schedule(next: string | SafeMarkdownParam) {
    current = typeof next === 'string' ? { text: next, done: true } : next;
    if (current.done !== false) {
      if (rafId !== null) {
        cancelAnimationFrame(rafId);
        rafId = null;
      }
      flush();
      return;
    }
    if (rafId === null) {
      rafId = requestAnimationFrame(flush);
    }
  }

  schedule(param);

  return {
    update(next: string | SafeMarkdownParam) {
      schedule(next);
    },
    destroy() {
      destroyed = true;
      generation++;
      if (rafId !== null) {
        cancelAnimationFrame(rafId);
        rafId = null;
      }
    },
  };
}

export interface DiffLine {
  kind: 'header' | 'hunk' | 'add' | 'del' | 'context';
  text: string;
  oldLine?: number | null;
  newLine?: number | null;
}

export interface ExtractedDiff {
  path: string;
  proposed: boolean;
  added: number;
  removed: number;
  hasLineNumbers: boolean;
  lines: DiffLine[];
}

function splitPreservingContent(text: string): string[] {
  if (!text) return [];
  const normalized = text.endsWith('\n') ? text.slice(0, -1) : text;
  return normalized.length === 0 ? [''] : normalized.split('\n');
}

function cleanDiffPath(raw: string): string {
  const trimmed = raw.trim().replace(/^["']|["']$/g, '').split('\t')[0];
  return trimmed.replace(/^[ab]\//, '');
}

/**
 * Extract all structured diffs (with real hunk counts & optional line numbers)
 * from unified diff tool output, `edit_file`, or single/multi-call `run_code` edits.
 */
export function extractStructuredDiffs(
  toolName: string,
  argsRaw: string,
  result: string | null,
): ExtractedDiff[] {
  if (result && looksLikeUnifiedDiff(result)) {
    const parsed = parseUnifiedDiff(result, argsRaw);
    return parsed ? [parsed] : [];
  }
  if (toolName === 'edit_file' && argsRaw.trim()) {
    const diff = synthesizeEditDiff(argsRaw);
    return diff ? [diff] : [];
  }
  if (toolName === 'run_code') {
    const out: ExtractedDiff[] = [];
    for (const args of codeModeEditCalls(argsRaw)) {
      const diff = synthesizeEditDiff(JSON.stringify(args));
      if (diff) out.push(diff);
    }
    return out;
  }
  return [];
}

/**
 * Extract one structured diff (returns null for multi-file `run_code` batches
 * so callers fall back to the full script while `extractStructuredDiffs` still
 * indexes every changed file).
 */
export function extractStructuredDiff(
  toolName: string,
  argsRaw: string,
  result: string | null,
): ExtractedDiff | null {
  const diffs = extractStructuredDiffs(toolName, argsRaw, result);
  return diffs.length === 1 ? diffs[0] : null;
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
    const escapes: Record<string, string> = { n: '\n', r: '\r', t: '\t', '\\': '\\', "'": "'", '"': '"' };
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

function parseUnifiedDiff(text: string, argsRaw: string): ExtractedDiff {
  const rawLines = text.split('\n');
  let oldPath = '';
  let newPath = '';
  let added = 0;
  let removed = 0;
  let inHunk = false;
  let oldCursor: number | null = null;
  let newCursor: number | null = null;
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
      const p = cleanDiffPath(line.slice(4));
      if (p && p !== '/dev/null') oldPath = p;
      lines.push({ kind: 'header', text: line });
      continue;
    }
    if (line.startsWith('+++ ')) {
      inHunk = false;
      const p = cleanDiffPath(line.slice(4));
      if (p && p !== '/dev/null') newPath = p;
      lines.push({ kind: 'header', text: line });
      continue;
    }
    if (line.startsWith('@@')) {
      inHunk = true;
      const match = line.match(/^@@\s+-(\d+)(?:,\d+)?\s+\+(\d+)(?:,\d+)?\s+@@/);
      if (match) {
        oldCursor = Number(match[1]);
        newCursor = Number(match[2]);
        hasLineNumbers = true;
      } else {
        oldCursor = null;
        newCursor = null;
      }
      lines.push({ kind: 'hunk', text: line });
      continue;
    }

    if (inHunk && line.startsWith('+')) {
      added++;
      lines.push({ kind: 'add', text: line, oldLine: null, newLine: newCursor });
      if (newCursor !== null) newCursor++;
    } else if (inHunk && line.startsWith('-')) {
      removed++;
      lines.push({ kind: 'del', text: line, oldLine: oldCursor, newLine: null });
      if (oldCursor !== null) oldCursor++;
    } else if (inHunk && line.startsWith('\\')) {
      lines.push({ kind: 'context', text: line, oldLine: null, newLine: null });
    } else {
      lines.push({
        kind: 'context',
        text: line,
        oldLine: inHunk ? oldCursor : null,
        newLine: inHunk ? newCursor : null,
      });
      if (inHunk) {
        if (oldCursor !== null) oldCursor++;
        if (newCursor !== null) newCursor++;
      }
    }
  }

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

function synthesizeEditDiff(argsRaw: string): ExtractedDiff | null {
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
      for (const line of splitPreservingContent(pair.oldStr)) {
        removed++;
        lines.push({ kind: 'del', text: `-${line}` });
      }
      for (const line of splitPreservingContent(pair.newStr)) {
        added++;
        lines.push({ kind: 'add', text: `+${line}` });
      }
    });

    return {
      path,
      proposed: true,
      added,
      removed,
      hasLineNumbers: false,
      lines,
    };
  } catch {
    return null;
  }
}
