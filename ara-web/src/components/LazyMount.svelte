<!--
  Mounts a `lazyImport()` component handle once `when` first becomes true and keeps it mounted afterwards,
  so `<dialog>` close effects, exit transitions, and local state behave exactly as with a static
  import. The resolved component is passed to the snippet, keeping props fully type-checked:

    <LazyMount component={lazySettings} when={open}>
      {#snippet children(SettingsDialog)}<SettingsDialog {open} … />{/snippet}
    </LazyMount>
-->
<script lang="ts" generics="C extends Component<any, any, any>">
  import type { Component, Snippet } from 'svelte';
  import type { LazyImport } from '../lib/lazyImport.svelte';

  interface Props {
    component: LazyImport<C>;
    /** Load and mount once this is first true (defaults to immediately). */
    when?: boolean;
    children: Snippet<[C]>;
  }

  let { component, when = true, children }: Props = $props();
  let armed = $state(false);
  const active = $derived(when || armed);

  $effect(() => {
    if (!when) return;
    armed = true;
    // A failed chunk (e.g. a redeploy pruned it) surfaces via Vite's `vite:preloadError`, which
    // main.ts turns into a safe reload; the handle resets so a later `when` retries the import.
    component.load().catch(() => {});
  });
</script>

{#if active && component.current}
  {@render children(component.current)}
{/if}
