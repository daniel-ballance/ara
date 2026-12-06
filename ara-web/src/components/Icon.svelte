<script lang="ts">
  import type { IconName } from '../lib/icons';
  import { iconMarkup, loadLazyIcons } from '../lib/iconRegistry.svelte';

  interface Props {
    name: IconName;
    size?: number;
    strokeWidth?: number;
    class?: string;
  }

  let { name, size = 16, strokeWidth, class: className = '' }: Props = $props();
  const resolvedStroke = $derived(strokeWidth ?? (size <= 12 ? 2 : 1.75));
  // Shell icons resolve synchronously; lazy ones are pre-registered by the chunk that renders them.
  // A miss keeps the fixed-size <svg> box (no layout shift) and fills in once the table arrives.
  const markup = $derived(iconMarkup(name));

  $effect(() => {
    if (markup === undefined) loadLazyIcons().catch(() => {});
  });
</script>

<svg
  class="ara-icon {className}"
  width={size}
  height={size}
  viewBox="0 0 24 24"
  fill="none"
  stroke="currentColor"
  stroke-width={resolvedStroke}
  stroke-linecap="round"
  stroke-linejoin="round"
  aria-hidden="true"
>
  {@html markup ?? ''}
</svg>

<style>
  .ara-icon {
    display: inline-block;
    flex-shrink: 0;
    vertical-align: middle;
  }
</style>
