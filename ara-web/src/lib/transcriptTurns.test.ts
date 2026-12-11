import { describe, expect, it } from 'vitest';
import { buildTurnMeta, findPrompts } from './transcriptTurns';

describe('conversation prompt navigation', () => {
  const { userTurns } = buildTurnMeta([
    { rowKind: 'message', id: 'q', item: { id: 'q', kind: 'user', text: 'intro '.repeat(40) + 'Review\nthe release' } },
    { rowKind: 'message', id: 'a', item: { id: 'a', kind: 'assistant', text: 'Reply', done: true } },
    { rowKind: 'message', id: 'file', item: { id: 'file', kind: 'user', text: '' } },
  ]);

  it('searches full prompts and shows the match beyond the minimap label', () => {
    const found = findPrompts(userTurns, ' review THE ');
    expect(found).toHaveLength(1);
    expect(found[0].preview).toContain('Review the release');
    expect(found[0].anchorId).toBe('turn-1');
    expect(findPrompts(userTurns, 'Reply')).toEqual([]);
  });

  it('shows newest first, preserves attachment-only turns and leaves the minimap in order', () => {
    expect(findPrompts(userTurns, '')[0]).toMatchObject({ preview: 'Turn 2', anchorId: 'turn-2' });
    expect(userTurns[0].id).toBe('q');
  });
});
