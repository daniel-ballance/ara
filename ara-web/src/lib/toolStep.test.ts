import { expect, it, vi } from 'vitest';
import * as editDiff from './editDiff';
import * as toolIntent from './toolIntent';
import { ThreadStore } from './stores/thread.svelte';
import { groupTimelineRows } from './timelineRows';
import { analyzeToolStep } from './toolStep';

it('reuses completed tool analysis while assistant text streams and invalidates changed edits', () => {
  const thread = new ThreadStore('default', 'test');
  const historicalStep = {
    kind: 'tool' as const,
    id: 'edit',
    name: 'edit_file',
    argsRaw: JSON.stringify({ path: 'app.ts', old_string: 'before', new_string: 'after' }),
    argsComplete: true,
    result: 'Edited file',
    status: 'done' as const,
  };
  thread.items.push(historicalStep);
  const step = thread.items[0];
  if (step.kind !== 'tool') throw new Error('Expected tool step');

  const parseDiff = vi.spyOn(editDiff, 'extractStructuredDiffs');
  const describe = vi.spyOn(toolIntent, 'describeToolIntent');
  try {
    const initial = groupTimelineRows(thread.items, true);
    const analysis = analyzeToolStep(step);
    expect(initial[0]).toMatchObject({ rowKind: 'work', singleToolDiff: analysis.diff });
    expect(analysis.diff).toMatchObject({ path: 'app.ts', added: 1, removed: 1 });

    thread.applyEvent({ type: 'TEXT_MESSAGE_START', messageId: 'streaming' });
    for (let i = 0; i < 64; i++) {
      thread.applyEvent({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'streaming', delta: 'a' });
      expect(groupTimelineRows(thread.items, true)[0]).toMatchObject({
        rowKind: 'work',
        singleToolDiff: analysis.diff,
      });
      expect(analyzeToolStep(step)).toBe(analysis);
    }
    expect(parseDiff).toHaveBeenCalledTimes(1);
    expect(describe).toHaveBeenCalledTimes(1);

    step.argsRaw = JSON.stringify({ path: 'other.ts', old_string: 'old', new_string: 'new' });
    expect(analyzeToolStep(step).diff?.path).toBe('other.ts');
    expect(parseDiff).toHaveBeenCalledTimes(2);
  } finally {
    vi.restoreAllMocks();
  }
});
