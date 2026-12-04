import fc from 'fast-check';
import { expect, it } from 'vitest';
import {
  cleanDiffPath,
  computeLineDiff,
  describeToolIntent,
  extractStructuredDiff,
  extractStructuredDiffs,
  groupTimelineRows,
  parseUnifiedDiffs,
  summarizeEditedFiles,
  type EditIndexEntry,
} from './timeline';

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
    expect(work.editedFiles.map((f) => [f.path, f.added, f.removed])).toEqual([
      ['src/a.py', 2, 2],
      ['src/b.py', 2, 1],
    ]);
    expect(work.diffAdded).toBe(4);
    expect(work.diffRemoved).toBe(3);
  }
});

it.each([
  ['a/src/app.py', 'src/app.py'],
  ['b/src/app.py', 'src/app.py'],
  ['i/src/app.py', 'src/app.py'],
  ['w/src/app.py', 'src/app.py'],
  ['c/src/app.py', 'src/app.py'],
  ['o/src/app.py', 'src/app.py'],
  ['"i/dir with spaces/app.py"\t2026-12-04 06:43:00', 'dir with spaces/app.py'],
  ['src/app.py', 'src/app.py'],
  ['/dev/null', '/dev/null'],
])('strips git standard and mnemonic diff prefixes: %j -> %j', (raw, expected) => {
  expect(cleanDiffPath(raw)).toBe(expected);
});

it('parses unified diffs with mnemonic prefixes without fabricating renames', () => {
  const mnemonicDiff = [
    'diff --git i/src/app.py w/src/app.py',
    'index 0129a36..07cbf3a 100644',
    '--- i/src/app.py',
    '+++ w/src/app.py',
    '@@ -2,4 +2,6 @@',
    ' def greet(name: str) -> str:',
    '+    """Return a friendly greeting for name."""',
    '     return f"Hello, {name}!"',
    ' def total(values: list[float]) -> float:',
    '+    """Return the sum of the supplied values."""',
    '     result = 0.0',
    'total 0',
    '-rw-------. 1 user user 264 Dec  4 06:43 README.md',
  ].join('\n');

  const diffs = parseUnifiedDiffs(mnemonicDiff);
  expect(diffs).toHaveLength(1);
  expect(diffs[0]).toMatchObject({
    path: 'src/app.py',
    proposed: false,
    added: 2,
    removed: 0,
    hasLineNumbers: true,
  });

  // Real renames with mnemonic prefixes still show `old → new` without prefix noise.
  const renameDiff = [
    'diff --git c/src/old.py w/src/new.py',
    '--- c/src/old.py',
    '+++ w/src/new.py',
    '@@ -1 +1 @@',
    '-old',
    '+new',
  ].join('\n');
  expect(parseUnifiedDiffs(renameDiff)[0]).toMatchObject({
    path: 'src/old.py → src/new.py',
    added: 1,
    removed: 1,
  });

  // Multi-file patch output splits into one entry per file.
  const multiDiff = [
    'diff --git o/src/a.py w/src/a.py',
    '--- o/src/a.py',
    '+++ w/src/a.py',
    '@@ -1 +1 @@',
    '-x',
    '+y',
    'diff --git i/src/b.py w/src/b.py',
    '--- i/src/b.py',
    '+++ w/src/b.py',
    '@@ -1 +1,2 @@',
    ' keep',
    '+added',
  ].join('\n');
  expect(parseUnifiedDiffs(multiDiff).map((d) => [d.path, d.added, d.removed])).toEqual([
    ['src/a.py', 1, 1],
    ['src/b.py', 1, 0],
  ]);
});

it('does not ingest shell git diff or read_file patch output as file edits', () => {
  const gitDiffOut = [
    'diff --git i/src/app.py w/src/app.py',
    'index 0129a36..07cbf3a 100644',
    '--- i/src/app.py',
    '+++ w/src/app.py',
    '@@ -2,4 +2,5 @@',
    ' def greet(name: str) -> str:',
    '+    """Doc."""',
    '     return f"Hello, {name}!"',
  ].join('\n');

  expect(extractStructuredDiffs('shell', JSON.stringify({ command: 'git diff' }), gitDiffOut)).toEqual([]);
  expect(
    extractStructuredDiffs(
      'run_code',
      JSON.stringify({ code: "await shell(command=r'''git diff; ls -la''')" }),
      gitDiffOut,
    ),
  ).toEqual([]);
  expect(extractStructuredDiffs('read_file', JSON.stringify({ path: 'changes.patch' }), gitDiffOut)).toEqual([]);

  // Actual edit/patch tools returning a unified diff ARE parsed, with mnemonic prefixes stripped.
  expect(
    extractStructuredDiffs('apply_patch', JSON.stringify({ path: 'src/app.py' }), gitDiffOut),
  ).toMatchObject([{ path: 'src/app.py', added: 1, removed: 0, proposed: false }]);
});

it('excludes failed no-op edits and produces consistent counts for the 6-call edit + git diff turn', () => {
  const gitDiffAndLs = [
    'diff --git i/src/app.py w/src/app.py',
    'index 0129a36..07cbf3a 100644',
    '--- i/src/app.py',
    '+++ w/src/app.py',
    '@@ -2,4 +2,6 @@',
    ' def greet(name: str) -> str:',
    '+    """Return a friendly greeting for name."""',
    '     return f"Hello, {name}!"',
    ' def total(values: list[float]) -> float:',
    '+    """Return the sum of the supplied values."""',
    '     result = 0.0',
    'total 0',
    '-rw-------. 1 user user 264 Dec  4 06:43 README.md',
  ].join('\n');

  const rows = groupTimelineRows(
    [
      {
        kind: 'tool',
        id: 't1',
        name: 'run_code',
        argsRaw: JSON.stringify({ code: 'await read_file(path="src/app.py")' }),
        argsComplete: true,
        result: '[src/app.py | 16 lines]',
        status: 'done',
      },
      {
        kind: 'tool',
        id: 't2',
        name: 'run_code',
        argsRaw: JSON.stringify({
          code: 'await edit_file(path="src/app.py", old_text="def greet():\\n    return 1", new_text="def greet():\\n    \\"\\"\\"Doc.\\"\\"\\"\\n    return 1")',
        }),
        argsComplete: true,
        result: "Runtime error:\nTypeError: 'str' object can't be awaited",
        status: 'done',
      },
      {
        kind: 'tool',
        id: 't3',
        name: 'run_code',
        argsRaw: JSON.stringify({
          code: 'edit_file(path="src/app.py", old_text="def greet():\\n    return 1", new_text="def greet():\\n    \\"\\"\\"Doc.\\"\\"\\"\\n    return 1")',
        }),
        argsComplete: true,
        result: 'Runtime error:\nException: old_text not found in src/app.py. No changes were written.',
        status: 'done',
      },
      {
        kind: 'tool',
        id: 't4',
        name: 'run_code',
        argsRaw: JSON.stringify({ code: 'await read_file(path="src/app.py")' }),
        argsComplete: true,
        result: '[src/app.py | 17 lines]',
        status: 'done',
      },
      {
        kind: 'tool',
        id: 't5',
        name: 'run_code',
        argsRaw: JSON.stringify({
          code: 'edit_file(path="src/app.py", old_text="def total():\\n    return 0", new_text="def total():\\n    \\"\\"\\"Sum.\\"\\"\\"\\n    return 0")',
        }),
        argsComplete: true,
        result: 'Edited src/app.py.',
        status: 'done',
      },
      {
        kind: 'tool',
        id: 't6',
        name: 'run_code',
        argsRaw: JSON.stringify({ code: "await shell(command=r'''git diff; ls -la''')" }),
        argsComplete: true,
        result: gitDiffAndLs,
        status: 'done',
      },
    ],
    false,
  );

  expect(rows).toHaveLength(1);
  const work = rows[0];
  expect(work.rowKind).toBe('work');
  if (work.rowKind === 'work') {
    expect(work.toolCount).toBe(6);
    expect(work.summaryText).toBe('6 tool calls · 2 edits');
    expect(work.edits).toHaveLength(2);
    expect(work.edits.map((e) => e.stepId)).toEqual(['t2', 't5']);
    expect(work.edits.map((e) => [e.added, e.removed, e.proposed, e.detail])).toEqual([
      [1, 0, false, 'def greet():'],
      [1, 0, false, 'def total():'],
    ]);
    expect(work.editedFiles).toEqual([
      {
        path: 'src/app.py',
        displayName: 'app.py',
        added: 2,
        removed: 0,
        editCount: 2,
        latestStepId: 't5',
        proposed: false,
      },
    ]);
    expect(work.diffAdded).toBe(2);
    expect(work.diffRemoved).toBe(0);
    expect(new Set(work.edits.map((e) => e.path)).size).toBe(1);
  }

  // Verify synthesized diff renders unchanged prefix/suffix as context, not del+add,
  // and only marks pending/unapplied edits as proposed.
  const t5Args = JSON.stringify({
    code: 'edit_file(path="src/app.py", old_text="def total():\\n    return 0", new_text="def total():\\n    \\"\\"\\"Sum.\\"\\"\\"\\n    return 0")',
  });
  expect(extractStructuredDiff('run_code', t5Args, 'Edited src/app.py.', 'done')).toEqual({
    path: 'src/app.py',
    proposed: false,
    added: 1,
    removed: 0,
    hasLineNumbers: false,
    lines: [
      { kind: 'context', text: ' def total():' },
      { kind: 'add', text: '+    """Sum."""' },
      { kind: 'context', text: '     return 0' },
    ],
  });
  expect(extractStructuredDiff('run_code', t5Args, null, 'running')).toMatchObject({
    path: 'src/app.py',
    proposed: true,
    added: 1,
    removed: 0,
  });
});

it('counts distinct files in short work-group summaries and disambiguates duplicate basenames', () => {
  const rows = groupTimelineRows(
    [
      {
        kind: 'tool',
        id: 't1',
        name: 'read_file',
        argsRaw: JSON.stringify({ path: 'src/app.py' }),
        argsComplete: true,
        result: 'ok',
        status: 'done',
      },
      {
        kind: 'tool',
        id: 't2',
        name: 'edit_file',
        argsRaw: JSON.stringify({ path: 'src/app.py', old_text: 'a', new_text: 'b' }),
        argsComplete: true,
        result: 'Edited src/app.py.',
        status: 'done',
      },
      {
        kind: 'tool',
        id: 't3',
        name: 'edit_file',
        argsRaw: JSON.stringify({ path: 'src/app.py', old_text: 'c', new_text: 'd\ne' }),
        argsComplete: true,
        result: 'Edited src/app.py.',
        status: 'done',
      },
    ],
    false,
  );
  const work = rows[0];
  expect(work.rowKind).toBe('work');
  if (work.rowKind === 'work') {
    expect(work.summaryText).toBe('Read 1 file · Edited 1 file');
    expect(work.edits).toHaveLength(2);
    expect(work.editedFiles).toEqual([
      {
        path: 'src/app.py',
        displayName: 'app.py',
        added: 3,
        removed: 2,
        editCount: 2,
        latestStepId: 't3',
        proposed: false,
      },
    ]);
  }

  const disambiguated = summarizeEditedFiles([
    { stepId: 's1', path: 'src/a/index.ts', added: 2, removed: 1, proposed: true },
    { stepId: 's2', path: 'src/b/index.ts', added: 4, removed: 0, proposed: false },
    { stepId: 's3', path: 'src/a/index.ts', added: 1, removed: 2, proposed: true },
  ]);
  expect(disambiguated).toEqual([
    {
      path: 'src/a/index.ts',
      displayName: 'a/index.ts',
      added: 3,
      removed: 3,
      editCount: 2,
      latestStepId: 's3',
      proposed: true,
    },
    {
      path: 'src/b/index.ts',
      displayName: 'b/index.ts',
      added: 4,
      removed: 0,
      editCount: 1,
      latestStepId: 's2',
      proposed: false,
    },
  ]);
});

it('summarizeEditedFiles preserves unique paths and exact summed line totals', () => {
  const entryArb: fc.Arbitrary<EditIndexEntry> = fc.record({
    stepId: fc.string({ minLength: 1, maxLength: 8 }),
    path: fc.constantFrom('src/app.py', 'src/a/index.ts', 'src/b/index.ts', 'README.md'),
    added: fc.integer({ min: 0, max: 500 }),
    removed: fc.integer({ min: 0, max: 500 }),
    proposed: fc.boolean(),
  });

  fc.assert(
    fc.property(fc.array(entryArb, { maxLength: 20 }), (entries) => {
      const files = summarizeEditedFiles(entries);
      const uniquePaths = new Set(entries.map((e) => e.path));
      expect(files.length).toBe(uniquePaths.size);
      expect(new Set(files.map((f) => f.path)).size).toBe(files.length);
      expect(files.reduce((sum, f) => sum + f.added, 0)).toBe(
        entries.reduce((sum, e) => sum + e.added, 0),
      );
      expect(files.reduce((sum, f) => sum + f.removed, 0)).toBe(
        entries.reduce((sum, e) => sum + e.removed, 0),
      );
      expect(files.reduce((sum, f) => sum + f.editCount, 0)).toBe(entries.length);
    }),
  );
});

it('computeLineDiff reconstructs both inputs and ignores unchanged context lines', () => {
  const lineArb = fc.constantFrom('a', 'b', 'c', 'd', 'e', '    return x', '');
  const linesArb = fc.array(lineArb, { maxLength: 20 });

  fc.assert(
    fc.property(linesArb, linesArb, linesArb, linesArb, (prefix, oldCore, newCore, suffix) => {
      const coreDiff = computeLineDiff(oldCore, newCore);
      const paddedOld = [...prefix, ...oldCore, ...suffix];
      const paddedNew = [...prefix, ...newCore, ...suffix];
      const paddedDiff = computeLineDiff(paddedOld, paddedNew);

      // Reconstruct both old and new sequences from emitted diff lines.
      const rebuiltOld = paddedDiff.lines
        .filter((l) => l.kind === 'context' || l.kind === 'del')
        .map((l) => l.text.slice(1));
      const rebuiltNew = paddedDiff.lines
        .filter((l) => l.kind === 'context' || l.kind === 'add')
        .map((l) => l.text.slice(1));

      expect(rebuiltOld).toEqual(paddedOld);
      expect(rebuiltNew).toEqual(paddedNew);
      expect(paddedDiff.added).toBe(paddedDiff.lines.filter((l) => l.kind === 'add').length);
      expect(paddedDiff.removed).toBe(paddedDiff.lines.filter((l) => l.kind === 'del').length);
      expect(paddedOld.length - paddedDiff.removed + paddedDiff.added).toBe(paddedNew.length);
      // Wrapping with identical context lines must never inflate added/removed counts.
      expect(paddedDiff.added).toBe(coreDiff.added);
      expect(paddedDiff.removed).toBe(coreDiff.removed);
    }),
  );

  fc.assert(
    fc.property(linesArb, (same) => {
      const diff = computeLineDiff(same, same);
      expect(diff.added).toBe(0);
      expect(diff.removed).toBe(0);
      expect(diff.lines.every((l) => l.kind === 'context')).toBe(true);
    }),
  );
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
