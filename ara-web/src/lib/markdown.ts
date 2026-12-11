import { safeMarkdown as render, type SafeMarkdownParam } from '@ara/ui/chat/markdown';
import { recordRender, renderStart, scheduleFirstPaint } from './client-perf';
import { highlightCodeElement } from './highlight';

export { renderMarkdownToHtml, stripChatGPTPuaMarkup } from '@ara/ui/chat/markdown';

export function safeMarkdown(node: HTMLElement, param: string | SafeMarkdownParam) {
  return render(node, param, { renderStart, recordRender, scheduleFirstPaint, highlightCodeElement });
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
