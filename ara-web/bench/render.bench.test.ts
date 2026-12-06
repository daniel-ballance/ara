import { writeFileSync } from 'node:fs';
import { expect, test } from 'vitest';
import { loadHighlighter } from '../src/lib/highlight';
import { renderMarkdownToHtml } from '../src/lib/markdown';
import { applyAguiEvent, createReducerState } from '../src/lib/stores/reducer';
import { groupTimelineRows } from '../src/lib/timeline';
import type { AGUIEvent } from '../src/lib/types';

const diff = Array.from({ length: 400 }, (_, i) => `${i % 2 === 0 ? '-' : '+'}const line_${i} = ${i};`).join('\n');
const code = Array.from({ length: 40 }, (_, i) => `const value${i} = { name: "item", index: ${i} };`).join('\n');
const markdown = [
  '# Benchmark fixture', ...Array.from({ length: 20 }, () => 'Fixture text with **bold** and `code`.'),
  '```javascript', code, '```', '```diff', diff, '```',
].join('\n\n');
const events: AGUIEvent[] = [{ type: 'RUN_STARTED' }];
for (let i = 0; i < 24; i++) {
  const toolCallId = `tool-${i}`;
  events.push(
    { type: 'TOOL_CALL_START', toolCallId, toolCallName: 'edit_file' },
    { type: 'TOOL_CALL_ARGS', toolCallId, delta: '{"path":"fixture.ts"}' },
    { type: 'TOOL_CALL_END', toolCallId },
    { type: 'TOOL_CALL_RESULT', toolCallId, content: diff },
  );
}
events.push({ type: 'TEXT_MESSAGE_START', messageId: 'assistant' });
for (const delta of markdown.match(/.{1,40}|\n/g) ?? []) {
  events.push({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'assistant', delta });
}
events.push({ type: 'TEXT_MESSAGE_END', messageId: 'assistant' }, { type: 'RUN_FINISHED' });

function replay() {
  const state = createReducerState();
  for (const event of events) applyAguiEvent(state, event, { now: () => 500, makeId: () => 'fixture' });
  return state;
}

function measure(name: string, work: () => unknown) {
  for (let i = 0; i < 10; i++) work();
  const values = Array.from({ length: 40 }, () => {
    const start = performance.now();
    work();
    return performance.now() - start;
  }).sort((a, b) => a - b);
  return {
    name, unit: 'ms', gated: true, minimum: values[0], maximum: values.at(-1),
    p50: (values[19] + values[20]) / 2, p95: values[Math.ceil(values.length * 0.95) - 1],
  };
}

test('fixed web render workloads', async () => {
  const output = process.env.ARA_BENCH_OUT;
  expect(output, 'ARA_BENCH_OUT must name the report destination').toBeTruthy();
  const state = replay();
  expect(state.items).toHaveLength(25);
  expect(renderMarkdownToHtml(markdown)).toContain('<pre');
  const highlightToHtml = await loadHighlighter();
  if (!highlightToHtml) throw new Error('Could not load the highlight engine');
  expect(highlightToHtml(diff, 'diff')).toContain('hljs-addition');
  expect(groupTimelineRows(state.items, false).length).toBeGreaterThan(0);
  const results = [
    measure('web markdown', () => renderMarkdownToHtml(markdown)),
    measure('web highlight', () => {
      highlightToHtml(code, 'javascript');
      highlightToHtml(diff, 'diff');
    }),
    measure('web AG-UI replay', replay),
    measure('web timeline', () => groupTimelineRows(state.items, false)),
  ];
  writeFileSync(output!, JSON.stringify(results));
});
