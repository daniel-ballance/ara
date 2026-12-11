import type { TimelineRow } from './timelineRows';

export function buildTurnMeta(timelineRows: TimelineRow[]) {
  const turnIndexByRowId = new Map<string, number>();
  const turnAnchorByRowId = new Map<string, string>();
  const userTurns: Array<{ id: string; anchorId: string; index: number; label: string; text: string }> = [];
  let currentTurnIdx = -1;
  let lastAssistantRowId: string | null = null;
  for (const row of timelineRows) {
    if ((row.rowKind === 'message' && row.item.kind === 'user') || row.rowKind === 'surface-action') {
      currentTurnIdx += 1;
      if (row.rowKind === 'message' && row.item.kind === 'user') {
        const anchorId = `turn-${userTurns.length + 1}`;
        const snippet =
          row.item.text.trim().replace(/\s+/g, ' ').slice(0, 64) || `Turn ${userTurns.length + 1}`;
        turnAnchorByRowId.set(row.id, anchorId);
        userTurns.push({
          id: row.id,
          anchorId,
          index: userTurns.length,
          label: snippet,
          text: row.item.text,
        });
      }
    } else if (row.rowKind === 'message' && row.item.kind === 'assistant' && row.item.done) {
      lastAssistantRowId = row.id;
    }
    if (currentTurnIdx >= 0) {
      turnIndexByRowId.set(row.id, currentTurnIdx);
    }
  }
  return { turnIndexByRowId, turnAnchorByRowId, userTurns, lastAssistantRowId };
}

export interface TurnNavigation {
  turns: ReturnType<typeof buildTurnMeta>['userTurns'];
  active: string | null;
  jump: (anchor: string) => void;
}

/** Keep a matching phrase visible even when it is buried in a long prompt. */
export function findPrompts(turns: TurnNavigation['turns'], query: string) {
  const needle = query.trim().replace(/\s+/g, ' ').toLowerCase();
  return turns.flatMap((turn) => {
    const text = turn.text.trim().replace(/\s+/g, ' ') || turn.label;
    const match = text.toLowerCase().indexOf(needle);
    if (match < 0) return [];
    const start = Math.max(0, match - 32);
    const end = start + 160;
    const preview = (start ? '…' : '') + text.slice(start, end) + (end < text.length ? '…' : '');
    return [{ ...turn, preview }];
  }).reverse();
}
