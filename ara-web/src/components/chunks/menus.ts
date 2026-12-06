// Lazy chunk: popover/sheet menus that only exist while open (composer effort/permission sheet,
// sidebar thread actions). Fetched on first hover/focus/press of a trigger.
// Registers the non-shell icon table so this chunk's icons render synchronously on first mount.
import '../../lib/iconsLazy';
export { default as ComposerChoiceSheet } from '../ComposerChoiceSheet.svelte';
export { default as ThreadRowMenu } from '../sidebar/ThreadRowMenu.svelte';
