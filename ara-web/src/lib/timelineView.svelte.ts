import { recordRender, renderStart } from './client-perf';
import { lazyGroupTimelineRows, preloadTranscript } from './lazyComponents';
import type { WorkbenchStore } from './stores/workbench.svelte';
import type { EditIndexEntry, TimelineRow } from './timelineRows';
import { buildTurnMeta } from './transcriptTurns';

/**
 * Reactive timeline projection for the shell. The row-grouping pipeline (editDiff/toolIntent/
 * toolStep) ships in the lazy transcript chunk: it is warmed once the thread has content or a draft
 * is typed, so an empty-chat cold start never downloads it. Call during component init.
 */
export function createTimelineView(store: WorkbenchStore) {
  const hasContent = $derived(store.items.length > 0 || Object.keys(store.surfacesById).length > 0);
  const rows = $derived.by((): TimelineRow[] => {
    const groupTimelineRows = lazyGroupTimelineRows.current;
    if (!groupTimelineRows) return [];
    const start = renderStart();
    const grouped = groupTimelineRows(store.items, store.isRunning, store.surfacesById);
    recordRender('timeline', start);
    return grouped;
  });
  const cumulativeEdits = $derived(
    rows.flatMap((row): EditIndexEntry[] => (row.rowKind === 'work' ? row.edits : [])),
  );
  const changedFileCount = $derived(new Set(cumulativeEdits.map((e) => e.path)).size);
  const hasWorkGroups = $derived(rows.some((r) => r.rowKind === 'work'));
  const turnMeta = $derived(buildTurnMeta(rows));

  $effect(() => {
    if (hasContent || store.composerDraft) preloadTranscript();
  });

  return {
    /** Content exists but the grouping chunk has not landed yet: keep the transcript hidden. */
    get pending() { return hasContent && !lazyGroupTimelineRows.current; },
    get rows() { return rows; },
    get cumulativeEdits() { return cumulativeEdits; },
    get changedFileCount() { return changedFileCount; },
    get hasWorkGroups() { return hasWorkGroups; },
    get turnMeta() { return turnMeta; },
  };
}
