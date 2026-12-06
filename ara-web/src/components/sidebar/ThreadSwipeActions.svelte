<script lang="ts">
  import Icon from '../Icon.svelte';
  import type { SwipeAction, SwipeState } from '../../lib/threadSwipe';

  let { swipe, actions, onAction }: {
    swipe: SwipeState;
    actions: SwipeAction[];
    onAction: (id: SwipeAction['id']) => void;
  } = $props();
</script>

<!-- Mirrors the row menu for touch; assistive tech uses the menu button instead. -->
<div
  class="swipe-actions"
  aria-hidden="true"
  style:inline-size="{Math.max(-swipe.x, 0)}px"
  data-armed={swipe.armed}
>
  {#each actions as action, i (action.id)}
    <button
      type="button"
      class="swipe-action"
      data-primary={i === 0}
      tabindex="-1"
      onclick={() => onAction(action.id)}
    >
      <span class="swipe-circle"><Icon name={action.icon} size={14} /></span>
      <span class="swipe-label">{action.label}</span>
    </button>
  {/each}
</div>

<style>

  .swipe-actions {
    position: absolute;
    inset-block-start: 0;
    inset-inline-end: 0;
    block-size: var(--h-row);
    display: flex;
    justify-content: flex-end;
    overflow: hidden;
  }

  .swipe-action {
    all: unset;
    flex: 0 0 60px;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 1px;
    cursor: pointer;
    color: var(--text-muted);
    -webkit-tap-highlight-color: transparent;
  }
  .swipe-actions[data-armed='true'] .swipe-action[data-primary='true'] {
    flex: 1 1 auto;
  }

  .swipe-actions[data-armed='true'] .swipe-action:not([data-primary='true']) {
    display: none;
  }

  .swipe-circle {
    display: grid;
    place-items: center;
    inline-size: 1.75rem;
    block-size: 1.75rem;
    border-radius: var(--r-full);
    background: var(--wash-press);
    color: var(--text);
  }

  .swipe-action[data-primary='true'] .swipe-circle {
    background: var(--accent);
    color: var(--accent-ink);
  }

  .swipe-label {
    font-size: 0.625rem;
    font-weight: 500;
    line-height: 1;
  }
</style>
