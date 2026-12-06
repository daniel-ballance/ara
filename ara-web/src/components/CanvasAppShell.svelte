<script lang="ts">
  import type { Snippet } from 'svelte';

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

  $effect(() => {
    const el = copilotDialogEl;
    if (!el) return;
    const shouldShowModal = compactViewport && copilotOpen;
    if (shouldShowModal && !el.open) {
      el.showModal();
    } else if (!shouldShowModal && el.open) {
      el.close();
    }
  });

  function handleDialogClose() {
    if (compactViewport && copilotOpen) {
      onCloseCopilot();
    }
  }

  function handleDialogClick(event: MouseEvent) {
    const el = copilotDialogEl;
    if (!el) return;
    if (event.target === el) {
      el.close();
    }
  }
</script>

<div class="canvas-app-shell" data-copilot-open={copilotOpen && !compactViewport ? 'true' : 'false'}>
  <main class="canvas-app-primary" aria-label="Canvas application">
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
    aria-label="Ara copilot"
    onclose={handleDialogClose}
    onclick={handleDialogClick}
  >
    <div class="canvas-app-copilot-sheet-inner">
      {@render copilot()}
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

  .canvas-app-copilot-sheet:modal {
    overscroll-behavior: contain;
  }

  .canvas-app-copilot-sheet::backdrop {
    background: rgb(0 0 0 / 0.45);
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
