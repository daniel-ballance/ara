import { marked } from 'marked';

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
  const safeHref = href && /^(https?:|mailto:|#)/i.test(href.trim()) ? href.trim() : '#';
  const titleAttr = title ? ` title="${escapeAttr(title)}"` : '';
  const external = /^https?:/i.test(safeHref)
    ? ' target="_blank" rel="noopener noreferrer"'
    : '';
  return `<a href="${escapeAttr(safeHref)}"${titleAttr}${external}>${text}</a>`;
};
renderer.code = function ({ text, lang }) {
  const safeLang = (lang || '').replace(/[^a-z0-9_-]/gi, '');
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
  domPurifyPromise ??= import('dompurify').then((mod) => mod.default ?? (mod as unknown as DOMPurifyModule['default']));
  return domPurifyPromise;
}

type ElementWithSetHTML = HTMLElement & {
  setHTML?: (html: string, options?: { sanitizer?: { elements: string[]; attributes: string[] } }) => void;
};

/**
 * Safely sanitize and inject HTML using the native Sanitizer API (`setHTML`)
 * when supported, falling back to lazy-loaded DOMPurify in older engines.
 */
export async function safeSetHTML(el: HTMLElement, html: string): Promise<void> {
  const target = el as ElementWithSetHTML;
  if ('setHTML' in Element.prototype && typeof target.setHTML === 'function') {
    target.setHTML(html, {
      sanitizer: {
        elements: ALLOWED_ELEMENTS,
        attributes: ALLOWED_ATTRIBUTES,
      },
    });
    // Ensure scrollable code blocks carry an accessible label after sanitization.
    for (const pre of el.querySelectorAll('pre')) {
      if (!pre.hasAttribute('aria-label')) {
        pre.setAttribute('aria-label', 'Code snippet');
      }
    }
    return;
  }

  const DOMPurify = await loadDOMPurify();
  el.innerHTML = DOMPurify.sanitize(html, {
    ALLOWED_TAGS: [...ALLOWED_ELEMENTS, '#text'],
    ALLOWED_ATTR: ALLOWED_ATTRIBUTES,
    ALLOW_ARIA_ATTR: false,
    ALLOW_DATA_ATTR: false,
    KEEP_CONTENT: false,
  });
  for (const pre of el.querySelectorAll('pre')) {
    if (!pre.hasAttribute('aria-label')) {
      pre.setAttribute('aria-label', 'Code snippet');
    }
  }
}

/** Svelte action that renders sanitized Markdown into an element. */
export function safeMarkdown(node: HTMLElement, markdown: string) {
  let version = 0;

  function apply(src: string) {
    const token = ++version;
    const html = renderMarkdownToHtml(src);
    void safeSetHTML(node, html).then(() => {
      if (token !== version) return;
    });
  }

  apply(markdown);

  return {
    update(nextMarkdown: string) {
      apply(nextMarkdown);
    },
  };
}

export interface DiffLine {
  kind: 'header' | 'hunk' | 'add' | 'del' | 'context';
  text: string;
}

/** Detect unified diffs in tool results or synthesize one from `edit_file` args. */
export function extractUnifiedDiff(
  toolName: string,
  argsRaw: string,
  result: string | null,
): DiffLine[] | null {
  if (result && looksLikeUnifiedDiff(result)) {
    return parseUnifiedDiff(result);
  }
  if (toolName === 'edit_file' && argsRaw.trim()) {
    try {
      const parsed = JSON.parse(argsRaw) as Record<string, unknown>;
      const oldStr =
        typeof parsed.old_string === 'string'
          ? parsed.old_string
          : typeof parsed.old_text === 'string'
            ? parsed.old_text
            : null;
      const newStr =
        typeof parsed.new_string === 'string'
          ? parsed.new_string
          : typeof parsed.new_text === 'string'
            ? parsed.new_text
            : null;
      const path = String(parsed.path || parsed.file_path || 'file');
      if (oldStr !== null && newStr !== null) {
        const lines: DiffLine[] = [
          { kind: 'header', text: `--- a/${path}` },
          { kind: 'header', text: `+++ b/${path}` },
          { kind: 'hunk', text: '@@ edit_file @@' },
        ];
        for (const line of oldStr.split('\n')) {
          lines.push({ kind: 'del', text: `-${line}` });
        }
        for (const line of newStr.split('\n')) {
          lines.push({ kind: 'add', text: `+${line}` });
        }
        return lines;
      }
    } catch {
      // Ignore partial JSON while streaming
    }
  }
  return null;
}

function looksLikeUnifiedDiff(text: string): boolean {
  const lines = text.split('\n', 40);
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

function parseUnifiedDiff(text: string): DiffLine[] {
  return text.split('\n').map((line): DiffLine => {
    if (line.startsWith('diff --git') || line.startsWith('--- ') || line.startsWith('+++ ')) {
      return { kind: 'header', text: line };
    }
    if (line.startsWith('@@')) {
      return { kind: 'hunk', text: line };
    }
    if (line.startsWith('+')) {
      return { kind: 'add', text: line };
    }
    if (line.startsWith('-')) {
      return { kind: 'del', text: line };
    }
    return { kind: 'context', text: line };
  });
}
