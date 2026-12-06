// Lazy chunk: transcript rows, composer cards, and the row-grouping pipeline (editDiff/toolIntent/
// toolStep), fetched once a thread has content to show or a draft is being typed.
// Registers the non-shell icon table so this chunk's icons render synchronously on first mount.
import '../../lib/iconsLazy';
export { default as InterruptCards } from '../InterruptCards.svelte';
export { default as MessageRow } from '../MessageRow.svelte';
export { default as WorkGroup } from '../WorkGroup.svelte';
export { groupTimelineRows } from '../../lib/timelineRows';
