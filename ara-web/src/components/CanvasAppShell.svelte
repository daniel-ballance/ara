<script lang="ts">
  import type { Snippet } from 'svelte';
  import { attachBackdropLightDismiss, captureOpener, restoreOpener } from '../lib/sheet';
  import Icon from './Icon.svelte';

  interface Props {
    copilotOpen: boolean;
    compactViewport: boolean;
    onCloseCopilot: () => void;
    canvas: Snippet;
    copilot: Snippet;
  }

  let {
    copilotOpen,
    compactViewport,
    onCloseCopilot,
    canvas,
    copilot,
  }: Props = $props();

  let copilotDialogEl: HTMLDialogElement | undefined = $state();
  let openerEl: HTMLElement | null = null;
  const sheetOpen = $derived(compactViewport && copilotOpen);
  // The transcript (`#main-content`) is only mounted while the copilot is visible; otherwise the
  // Canvas itself is the skip-link target so `<a href="#main-content">` never dangles.
  const canvasIsMainContent = $derived(!copilotOpen);

  $effect(() => {
    const el = copilotDialogEl;
    if (!el) return;
    return attachBackdropLightDismiss(el);
  });

  $effect(() => {
    const el = copilotDialogEl;
    if (!el) return;
    if (sheetOpen && !el.open) {
      openerEl = captureOpener();
      el.showModal();
    } else if (!sheetOpen && el.open) {
      el.close();
    }
  });

  function handleDialogClose() {
    const opener = openerEl;
    openerEl = null;
    if (compactViewport && copilotOpen) {
      onCloseCopilot();
    }
    queueMicrotask(() => restoreOpener(opener, copilotDialogEl));
  }
</script>

<div class="canvas-app-shell" data-copilot-open={copilotOpen && !compactViewport ? 'true' : 'false'}>
  <main
    class="canvas-app-primary"
    id={canvasIsMainContent ? 'main-content' : undefined}
    aria-label="Canvas application"
  >
    {@render canvas()}
  </main>

  {#if !compactViewport && copilotOpen}
    <aside class="canvas-app-copilot-rail" aria-label="Ara copilot">
      {@render copilot()}
    </aside>
  {/if}
</div>

{#if compactViewport}
  <dialog
    bind:this={copilotDialogEl}
    class="canvas-app-copilot-sheet"
    {...{ closedby: 'any' } as Record<string, string>}
    aria-label="Ara copilot"
    onclose={handleDialogClose}
  >
    <div class="canvas-app-copilot-sheet-inner">
      <div class="canvas-app-copilot-sheet-bar">
        <span class="canvas-app-copilot-sheet-title">Copilot</span>
        <button
          type="button"
          class="icon-btn canvas-app-copilot-close"
          aria-label="Close copilot"
          title="Close copilot"
          onclick={onCloseCopilot}
        >
          <Icon name="x" size={16} />
        </button>
      </div>
      {#if copilotOpen}
        {@render copilot()}
      {/if}
    </div>
  </dialog>
{/if}

<style>
  .canvas-app-shell {
    flex: 1 1 auto;
    min-width: 0;
    min-height: 0;
    display: flex;
    flex-direction: row;
    height: 100%;
    overflow: hidden;
  }

  .canvas-app-primary {
    flex: 1 1 auto;
    min-width: 0;
    min-height: 0;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }

  .canvas-app-copilot-rail {
    flex: 0 0 min(420px, 38vw);
    min-width: 320px;
    max-width: 520px;
    min-height: 0;
    display: flex;
    flex-direction: column;
    border-left: 1px solid var(--border);
    background: var(--bg);
    overflow: hidden;
  }

  .canvas-app-copilot-sheet {
    margin: 0 0 0 auto;
    padding: 0;
    border: 0;
    border-left: 1px solid var(--border);
    width: min(420px, 92vw);
    max-width: 100vw;
    height: 100dvh;
    max-height: 100dvh;
    background: var(--bg);
    color: var(--text);
  }

  /* iOS keyboard: pin the sheet inside the visual viewport like `.drawer-dialog` (mobile.css). */
  :global(:root[data-vv-pinned='true']) .canvas-app-copilot-sheet {
    position: fixed;
    inset-block-start: var(--vv-top, 0px);
    inset-block-end: auto;
    height: var(--vv-height, 100dvh);
    max-height: var(--vv-height, 100dvh);
  }

  .canvas-app-copilot-sheet:modal {
    overscroll-behavior: contain;
  }

  .canvas-app-copilot-sheet::backdrop {
    background: var(--backdrop);
    overflow: hidden;
    overscroll-behavior: contain;
  }

  .canvas-app-copilot-sheet-inner {
    height: 100%;
    min-height: 0;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }

  /* One-tap dismiss on phones; the sheet bar owns the top safe area so the chat header below it
   * (and its first button's focus ring) is never flush against the clipped sheet edge. */
  .canvas-app-copilot-sheet-bar {
    flex: 0 0 auto;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    padding-block: max(var(--sp-1), env(safe-area-inset-top, 0px)) var(--sp-1);
    padding-inline: var(--sp-3) max(var(--sp-1h), env(safe-area-inset-right, 0px));
    border-block-end: 1px solid var(--border-faint);
    background: var(--canvas);
  }

  :global(:root[data-vv-pinned='true']) .canvas-app-copilot-sheet-bar {
    padding-block-start: var(--sp-1);
  }

  .canvas-app-copilot-sheet-title {
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text);
  }

  .canvas-app-copilot-close:focus-visible {
    outline-offset: -2px;
  }

  @media (pointer: coarse) {
    .canvas-app-copilot-close {
      inline-size: var(--target-size, 2.75rem);
      block-size: var(--target-size, 2.75rem);
    }
  }

  /* The chat header clips overflow; keep its edge buttons' focus rings inside the clip box. */
  .canvas-app-copilot-sheet-inner :global(.topbar) {
    padding-block-start: 0;
    min-block-size: 2.75rem;
  }

  .canvas-app-copilot-sheet-inner :global(.topbar :focus-visible) {
    outline-offset: -2px;
  }
</style>
