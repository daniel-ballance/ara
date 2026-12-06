// Lazy chunk: Canvas stage, the Canvas-first app shell, and the A2UI surface renderer (inline
// transcript cards share it, so pinning a card to Canvas needs no further fetch).
// Registers the non-shell icon table so this chunk's icons render synchronously on first mount.
import '../../lib/iconsLazy';
export { default as A2UISurface } from '../A2UISurface.svelte';
export { default as CanvasAppShell } from '../CanvasAppShell.svelte';
export { default as CanvasStage } from '../CanvasStage.svelte';
