<script lang="ts">
  import type { Snippet } from 'svelte';
  import { attachBackdropLightDismiss, captureOpener, restoreOpener } from '../lib/sheet';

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
</style>
