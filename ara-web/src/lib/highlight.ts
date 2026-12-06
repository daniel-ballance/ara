const EXT_TO_LANG: Record<string, string> = {
  py: 'python',
  ts: 'typescript',
  tsx: 'typescript',
  js: 'javascript',
  jsx: 'javascript',
  mjs: 'javascript',
  cjs: 'javascript',
  svelte: 'svelte',
  html: 'html',
  xml: 'xml',
  svg: 'xml',
  css: 'css',
  tcss: 'css',
  json: 'json',
  yaml: 'yaml',
  yml: 'yaml',
  toml: 'toml',
  ini: 'ini',
  sh: 'bash',
  bash: 'bash',
  zsh: 'bash',
  md: 'markdown',
  sql: 'sql',
  rs: 'rust',
  go: 'go',
  diff: 'diff',
  patch: 'diff',
};

export function inferLanguageFromPath(path: string): string | null {
  const cleaned = path.trim().split('/').pop() ?? '';
  if (!cleaned) return null;
  const lower = cleaned.toLowerCase();
  if (lower === 'makefile') return 'makefile';
  if (lower === 'dockerfile' || lower.startsWith('dockerfile.')) return 'dockerfile';
  const dot = lower.lastIndexOf('.');
  if (dot < 0) return null;
  return EXT_TO_LANG[lower.slice(dot + 1)] ?? null;
}

type Highlighter = typeof import('./highlightEngine').highlightToHtml;

let highlighter: Highlighter | undefined;
let loading: Promise<Highlighter | undefined> | undefined;

export function loadHighlighter(): Promise<Highlighter | undefined> {
  return loading ??= import('./highlightEngine').then(
    (engine) => highlighter = engine.highlightToHtml,
    () => {
      loading = undefined;
      return undefined;
    },
  );
}

/** Highlight a settled code element after sanitization. Plain text remains visible while loading. */
export function highlightCodeElement(codeEl: HTMLElement, lang?: string | null): void {
  if (!lang) return;
  const raw = codeEl.textContent ?? '';
  const apply = (highlight: Highlighter) => {
    const html = highlight(raw, lang);
    if (!html) return;
    codeEl.classList.add('hljs');
    codeEl.innerHTML = html;
  };
  if (highlighter) {
    apply(highlighter);
  } else {
    void loadHighlighter().then((highlight) => {
      if (highlight && codeEl.isConnected && codeEl.textContent === raw) apply(highlight);
    });
  }
}
