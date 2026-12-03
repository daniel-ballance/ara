import { expect, it } from 'vitest';
import { extractStructuredDiff, extractStructuredDiffs } from './markdown';
import { describeToolIntent, groupTimelineRows } from './timeline';

it.each(['', 'await '])('indexes standalone Code Mode edits with prefix %j', (prefix) => {
  const args = JSON.stringify({
    code: `${prefix}edit_file(path='src/app.py', old_text='before', new_text='after')`,
  });
  expect(describeToolIntent('run_code', args)).toMatchObject({ isCodeMode: true, target: 'src/app.py' });
  expect(extractStructuredDiff('run_code', args, null)).toMatchObject({
    path: 'src/app.py',
    proposed: true,
    added: 1,
    removed: 1,
    lines: [{ kind: 'del', text: '-before' }, { kind: 'add', text: '+after' }],
  });
});

it('shows batched literal replacements in synchronous Code Mode', () => {
  const args = JSON.stringify({
    code: `edit_file('src/app.py', replacements=[{'old_text': 'x', 'new_text': 'y'}, {'old_text': 'a', 'new_text': 'b'}])`,
  });
  expect(extractStructuredDiff('run_code', args, null)).toMatchObject({ path: 'src/app.py', added: 2, removed: 2 });
});

it('indexes every edited file across multi-edit run_code calls and skips comments', () => {
  const args = JSON.stringify({
    code: [
      "# edit_file('ignored.py', old_text='a', new_text='b')",
      "edit_file('src/a.py', old_text='one', new_text='two')",
      "await edit_file(path='src/b.py', old_text='foo', new_text='bar\\nbaz')",
      "edit_file('src/a.py', old_text='old2', new_text='new2')",
    ].join('\n'),
  });
  const diffs = extractStructuredDiffs('run_code', args, null);
  expect(diffs.map((d) => [d.path, d.added, d.removed])).toEqual([
    ['src/a.py', 2, 2],
    ['src/b.py', 2, 1],
  ]);
  expect(extractStructuredDiff('run_code', args, null)).toBeNull();

  const rows = groupTimelineRows(
    [
      {
        kind: 'tool',
        id: 't1',
        name: 'run_code',
        argsRaw: args,
        argsComplete: true,
        result: 'ok',
        status: 'done',
      },
    ],
    false,
  );
  const work = rows[0];
  expect(work.rowKind).toBe('work');
  if (work.rowKind === 'work') {
    expect(work.edits.map((e) => e.path)).toEqual(['src/a.py', 'src/b.py']);
    expect(work.diffAdded).toBe(4);
    expect(work.diffRemoved).toBe(3);
  }
});

it('places Turn 0 and Turn 1 command cards before the subsequent user messages', () => {
  const cards = Object.fromEntries([0, 1].map((i) => ['sf_' + i, {
    instanceId: 'sf_' + i, surfaceId: 'ext:card' + i, ownerKind: 'extension' as const,
    placement: 'inline' as const, contentRev: 1, size: 'normal' as const, stale: false,
    anchor: { toolCallId: null, ordinal: 0, turnIndex: i },
    payload: { kind: 'a2ui' as const, title: 'Card', components: [], catalogId: 'basic' },
    createdAt: '', updatedAt: '',
  }]));
  const rows = groupTimelineRows([
    { kind: 'user', id: 'u1', text: 'first' },
    { kind: 'assistant', id: 'a1', text: 'reply', done: true },
    { kind: 'user', id: 'u2', text: 'second' },
  ], false, cards);
  expect(rows.map((row) => row.id)).toEqual(['sf-sf_0', 'u1', 'a1', 'sf-sf_1', 'u2']);
});

it.each([
  ['render_surface', 'Render'], ['update_surface', 'Update'], ['promote_surface', 'Promote'],
  ['arrange_canvas', 'Arrange'], ['remove_surface', 'Remove'], ['read_canvas', 'Read'],
])('summarizes the %s Canvas tool with and without Code Mode', (name, verb) => {
  expect(describeToolIntent(name, '{}')).toMatchObject({ verb, category: 'surface', isCodeMode: false });
  expect(describeToolIntent('run_code', JSON.stringify({ code: 'await ' + name + '()' })))
    .toMatchObject({ verb, category: 'surface', isCodeMode: true });
});
