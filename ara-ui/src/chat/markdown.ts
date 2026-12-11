import { marked } from 'marked';
import { copyTextToClipboard } from '../clipboard';
import { highlightCodeElement } from '../visualizers/highlight';
import { copyIcons as ICONS } from './icons';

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

const CHATGPT_PUA_STRAY_RE = /[\ue200-\ue206]/g;
const CHATGPT_PUA_SPAN_RE = /\ue200([^\ue200\ue201\n]*)\ue201/g;
const CHATGPT_PUA_UNCLOSED_LINE_RE = /\ue200[^\ue200\ue201\n]*(?=\n|$)/g;

/**
 * Strip ChatGPT/Codex Private Use Area citation/markup spans (`\ue200cite\ue202...\ue201`,
 * `\ue203...\ue204`) while preserving human-readable `\ue200entity\ue202["type","Name",...]\ue201`
 * display labels so already-persisted sessions also render cleanly.
 */
export function stripChatGPTPuaMarkup(raw: string): string {
  if (!raw || !/[\ue200-\ue206]/.test(raw)) return raw;
  const cleaned = raw
    .replace(CHATGPT_PUA_SPAN_RE, (_match, body: string) => {
      const parts = body.split('\ue202');
      if (parts[0] === 'entity' && parts.length >= 2) {
        try {
          const parsed: unknown = JSON.parse(parts[1]);
          if (Array.isArray(parsed) && typeof parsed[1] === 'string') {
            return parsed[1];
          }
        } catch {
          return '';
        }
      }
      return '';
    })
    .replace(CHATGPT_PUA_UNCLOSED_LINE_RE, '');
  return cleaned.replace(CHATGPT_PUA_STRAY_RE, '');
}

export function renderMarkdownToHtml(markdown: string): string {
  if (!markdown) return '';
  const rendered = marked.parse(stripChatGPTPuaMarkup(markdown), { async: false });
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
 * Wrap tables in a horizontally scrollable named region so wide tables never widen the page,
 * both during streaming and once settled.
 */
function wrapTables(root: HTMLElement): void {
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

/**
 * Enhance sanitized `<pre>` blocks with a T3-Code-style header strip
 * (language badge + accessible Copy button) once content has settled.
 */
function enhanceSettledBlocks(root: HTMLElement, onCopied?: (msg: string) => void, highlight = highlightCodeElement): void {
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
      void highlight(codeEl, langLabel);
    }

    const wrapper = document.createElement('div');
    wrapper.className = 'code-block';

    const head = document.createElement('div');
    head.className = 'code-head';

    const langSpan = document.createElement('span');
    langSpan.className = 'code-lang';
    langSpan.textContent = langLabel;

    const copyGroup = document.createElement('span');
    copyGroup.className = 'code-copy-group';
    copyGroup.style.cssText = 'display:inline-flex;align-items:center;gap:0.25rem;';

    const statusEl = document.createElement('span');
    statusEl.className = 'code-copy-status';
    statusEl.setAttribute('role', 'status');
    statusEl.style.cssText =
      'font-family:var(--font-sans);font-size:var(--text-2xs);font-weight:500;color:var(--err-text);';

    const copyBtn = document.createElement('button');
    copyBtn.type = 'button';
    copyBtn.className = 'icon-btn code-copy-btn';
    copyBtn.setAttribute('aria-label', `Copy ${langLabel} code`);
    copyBtn.title = 'Copy code';
    copyBtn.append(makeSvgIcon(ICONS.copy, 13));

    let resetTimer: number | null = null;
    copyBtn.addEventListener('click', () => {
      const text = codeEl?.textContent ?? pre.textContent ?? '';
      void copyTextToClipboard(text).then((ok) => {
        if (resetTimer !== null) window.clearTimeout(resetTimer);
        if (ok) {
          delete copyBtn.dataset.failed;
          copyBtn.style.color = '';
          copyBtn.dataset.copied = 'true';
          copyBtn.title = 'Copied';
          copyBtn.replaceChildren(makeSvgIcon(ICONS.check, 13));
          statusEl.textContent = '';
          onCopied?.('Code copied to clipboard');
        } else {
          delete copyBtn.dataset.copied;
          copyBtn.dataset.failed = 'true';
          copyBtn.style.color = 'var(--err-text)';
          copyBtn.title = 'Copy failed';
          copyBtn.replaceChildren(makeSvgIcon(ICONS['triangle-alert'], 13));
          statusEl.textContent = 'Copy failed';
          onCopied?.('Copy failed');
        }
        resetTimer = window.setTimeout(
          () => {
            copyBtn.replaceChildren(makeSvgIcon(ICONS.copy, 13));
            delete copyBtn.dataset.copied;
            delete copyBtn.dataset.failed;
            copyBtn.style.color = '';
            copyBtn.title = 'Copy code';
            statusEl.textContent = '';
            resetTimer = null;
          },
          ok ? 1500 : 2400,
        );
      });
    });

    copyGroup.append(statusEl, copyBtn);
    head.append(langSpan, copyGroup);
    pre.replaceWith(wrapper);
    wrapper.append(head, pre);
  }

  wrapTables(root);
}

async function safeSetHTML(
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
  onCopyLink?: (url: string) => void;
}

interface RenderHooks {
  renderStart(runId: string): number;
  recordRender(kind: 'markdown', start: number): void;
  scheduleFirstPaint(runId: string, node: HTMLElement, isCurrent: () => boolean): void;
  highlightCodeElement: typeof highlightCodeElement;
}

/**
 * Svelte action that renders sanitized Markdown with animation-frame coalescing
 * during streaming and attaches code-block copy controls once settled.
 */
export function safeMarkdown(node: HTMLElement, param: string | SafeMarkdownParam, hooks?: RenderHooks) {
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
    const { text, done = true, onCopied, onCopyLink, perfRunId } = current;
    if (text === lastRenderedText && done === lastRenderedDone) return;
    lastRenderedText = text;
    lastRenderedDone = done;

    const token = ++generation;
    const started = hooks && perfRunId ? hooks.renderStart(perfRunId) : -1;
    const html = renderMarkdownToHtml(text);
    hooks?.recordRender('markdown', started);
    void safeSetHTML(node, html, () => !destroyed && token === generation).then((committed) => {
      if (!committed || destroyed || token !== generation) return;
      // Preserve readable source if a DOM implementation drops the entire fragment.
      if (!node.children.length && !node.textContent?.trim() && text) node.textContent = text;
      if (onCopyLink) {
        for (const link of node.querySelectorAll<HTMLAnchorElement>('a[href]')) {
          const url = link.href;
          link.title = `Copy link · ${url}`;
          link.addEventListener('click', (event) => {
            event.preventDefault();
            onCopyLink(url);
          });
        }
      }
      if (started >= 0 && perfRunId && node.textContent?.trim()) {
        hooks?.scheduleFirstPaint(perfRunId, node, () => !destroyed && token === generation);
      }
      if (done) {
        enhanceSettledBlocks(node, onCopied, hooks?.highlightCodeElement);
      } else {
        wrapTables(node);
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
