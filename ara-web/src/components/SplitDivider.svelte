<script lang="ts">
  import { CANVAS_SPLIT_MIN, CANVAS_SPLIT_MAX, CANVAS_SPLIT_DEFAULT } from '../lib/canvasSplit';
  import { onDestroy } from 'svelte';

  interface Props {
    ratio: number;
    containerEl: HTMLElement | undefined;
    onChangeRatio: (next: number, persist?: boolean) => void;
  }

  let { ratio, containerEl, onChangeRatio }: Props = $props();
  let dragging = $state(false);
  let activeCleanup: (() => void) | null = null;

  onDestroy(() => {
    activeCleanup?.();
    activeCleanup = null;
  });

  function handlePointerDown(event: PointerEvent) {
    if (!containerEl) return;
    event.preventDefault();
    activeCleanup?.();
    dragging = true;
    const target = event.currentTarget as HTMLElement;
    try {
      target.setPointerCapture(event.pointerId);
    } catch {
      // ignore if capture is unavailable
    }

    let latestRatio = ratio;

    const onMove = (e: PointerEvent) => {
      if (!containerEl) return;
      const rect = containerEl.getBoundingClientRect();
      if (rect.width <= 0) return;
      latestRatio = (e.clientX - rect.left) / rect.width;
      onChangeRatio(latestRatio, false);
    };

    const cleanup = () => {
      dragging = false;
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onUp);
      if (activeCleanup === cleanup) activeCleanup = null;
    };

    const onUp = () => {
      cleanup();
      onChangeRatio(latestRatio, true);
    };

    activeCleanup = cleanup;
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  }

  function handleKeyDown(event: KeyboardEvent) {
    if (event.key === 'ArrowLeft') {
      event.preventDefault();
      onChangeRatio(ratio - 0.03, true);
    } else if (event.key === 'ArrowRight') {
      event.preventDefault();
      onChangeRatio(ratio + 0.03, true);
    } else if (event.key === 'Home') {
      event.preventDefault();
      onChangeRatio(CANVAS_SPLIT_MIN, true);
    } else if (event.key === 'End') {
      event.preventDefault();
      onChangeRatio(CANVAS_SPLIT_MAX, true);
    } else if (event.key === 'Enter') {
      event.preventDefault();
      onChangeRatio(CANVAS_SPLIT_DEFAULT, true);
    }
  }
</script>

<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
<!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
<div
  class="stage-divider"
  class:dragging
  role="separator"
  aria-orientation="vertical"
  aria-label="Resize Canvas and Chat panes"
  aria-valuemin={CANVAS_SPLIT_MIN * 100}
  aria-valuemax={CANVAS_SPLIT_MAX * 100}
  aria-valuenow={Math.round(ratio * 100)}
  tabindex="0"
  onpointerdown={handlePointerDown}
  onkeydown={handleKeyDown}
>
  <span class="stage-divider-grip" aria-hidden="true"></span>
</div>

<style>
  .stage-divider {
    flex: 0 0 9px;
    display: grid;
    place-items: center;
    cursor: col-resize;
    touch-action: none;
    background: transparent;
    position: relative;
    user-select: none;
    outline: none;
  }

  .stage-divider::before {
    content: '';
    position: absolute;
    inset-block: 0;
    inset-inline-start: 50%;
    translate: -50% 0;
    inline-size: 1px;
    background: var(--stage-divider, var(--border-faint));
    transition: background var(--dur-1), inline-size var(--dur-1);
  }

  @media (hover: hover) {
    .stage-divider:hover::before {
      background: var(--accent);
      inline-size: 2px;
    }

    .stage-divider:hover .stage-divider-grip {
      opacity: 1;
      background: var(--accent);
    }
  }

  .stage-divider:focus-visible::before,
  .stage-divider.dragging::before {
    background: var(--accent);
    inline-size: 2px;
  }

  .stage-divider-grip {
    inline-size: 3px;
    block-size: 28px;
    border-radius: var(--r-full);
    background: var(--border-strong, var(--border));
    opacity: 0;
    transition: opacity var(--dur-1), background-color var(--dur-1);
    position: relative;
    z-index: 1;
  }

  .stage-divider:focus-visible .stage-divider-grip,
  .stage-divider.dragging .stage-divider-grip {
    opacity: 1;
    background: var(--accent);
  }

  @media (pointer: coarse), (hover: none) {
    .stage-divider-grip {
      inline-size: 4px;
      block-size: 40px;
      background: var(--text-faint, var(--border-strong));
      opacity: 0.85;
    }

    .stage-divider:active .stage-divider-grip {
      opacity: 1;
      background: var(--accent);
    }
  }

  @media (pointer: coarse) {
    /* Give touch users a full 44pt drag target without stealing excessive visual width. */
    .stage-divider {
      flex: 0 0 var(--target-size, 44px);
      min-inline-size: var(--target-size, 44px);
      margin-inline: -10px;
      z-index: 2;
    }
  }
</style>
