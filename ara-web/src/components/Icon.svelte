<script lang="ts">
  import { ICONS, type IconName } from '../lib/icons';

  interface Props {
    name: IconName;
    size?: number;
    strokeWidth?: number;
    class?: string;
  }

  let { name, size = 16, strokeWidth, class: className = '' }: Props = $props();
  const resolvedStroke = $derived(strokeWidth ?? (size <= 12 ? 2 : 1.75));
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
  {@html ICONS[name]}
</svg>

<style>
  .ara-icon {
    display: inline-block;
    flex-shrink: 0;
    vertical-align: middle;
  }
</style>
