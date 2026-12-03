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
