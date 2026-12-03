import { recordRender, renderStart } from './client-perf';
import hljs from 'highlight.js/lib/core';
import bash from 'highlight.js/lib/languages/bash';
import css from 'highlight.js/lib/languages/css';
import diff from 'highlight.js/lib/languages/diff';
import dockerfile from 'highlight.js/lib/languages/dockerfile';
import go from 'highlight.js/lib/languages/go';
import ini from 'highlight.js/lib/languages/ini';
import javascript from 'highlight.js/lib/languages/javascript';
import json from 'highlight.js/lib/languages/json';
import makefile from 'highlight.js/lib/languages/makefile';
import markdown from 'highlight.js/lib/languages/markdown';
import python from 'highlight.js/lib/languages/python';
import rust from 'highlight.js/lib/languages/rust';
import sql from 'highlight.js/lib/languages/sql';
import typescript from 'highlight.js/lib/languages/typescript';
import xml from 'highlight.js/lib/languages/xml';
import yaml from 'highlight.js/lib/languages/yaml';

hljs.registerLanguage('bash', bash);
hljs.registerLanguage('sh', bash);
hljs.registerLanguage('shell', bash);
hljs.registerLanguage('zsh', bash);
hljs.registerLanguage('css', css);
hljs.registerLanguage('tcss', css);
hljs.registerLanguage('diff', diff);
hljs.registerLanguage('patch', diff);
hljs.registerLanguage('dockerfile', dockerfile);
hljs.registerLanguage('go', go);
hljs.registerLanguage('ini', ini);
hljs.registerLanguage('toml', ini);
hljs.registerLanguage('javascript', javascript);
hljs.registerLanguage('js', javascript);
hljs.registerLanguage('jsx', javascript);
hljs.registerLanguage('json', json);
hljs.registerLanguage('makefile', makefile);
hljs.registerLanguage('make', makefile);
hljs.registerLanguage('markdown', markdown);
hljs.registerLanguage('md', markdown);
hljs.registerLanguage('python', python);
hljs.registerLanguage('py', python);
hljs.registerLanguage('rust', rust);
hljs.registerLanguage('rs', rust);
hljs.registerLanguage('sql', sql);
hljs.registerLanguage('typescript', typescript);
hljs.registerLanguage('ts', typescript);
hljs.registerLanguage('tsx', typescript);
hljs.registerLanguage('xml', xml);
hljs.registerLanguage('html', xml);
hljs.registerLanguage('svelte', xml);
hljs.registerLanguage('yaml', yaml);
hljs.registerLanguage('yml', yaml);

const MAX_HIGHLIGHT_CHARS = 60_000;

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

/**
 * Highlight a code string into safe `hljs` HTML (`<span class="hljs-...">`).
 * Returns `null` if the block is too large or the language is unknown.
 */
export function highlightToHtml(code: string, lang?: string | null): string | null {
  if (!code || code.length > MAX_HIGHLIGHT_CHARS) return null;
  const normalized = (lang ?? '').trim().toLowerCase();
  if (!normalized || normalized === 'text' || normalized === 'plaintext' || normalized === 'txt') {
    return null;
  }
  if (!hljs.getLanguage(normalized)) return null;
  const start = renderStart();
  try {
    return hljs.highlight(code, { language: normalized, ignoreIllegals: true }).value;
  } catch {
    return null;
  } finally {
    recordRender('highlight', start);
  }
}

/**
 * Highlight a settled `<code>` element in-place after sanitization.
 */
export function highlightCodeElement(codeEl: HTMLElement, lang?: string | null): void {
  const raw = codeEl.textContent ?? '';
  const html = highlightToHtml(raw, lang);
  if (!html) return;
  codeEl.classList.add('hljs');
  codeEl.innerHTML = html;
}
