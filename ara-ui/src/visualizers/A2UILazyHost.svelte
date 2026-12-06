<script lang="ts" generics="ChildProps extends object">
  import type { Component } from 'svelte';

  interface Props {
    loader: () => Promise<{ default: Component<ChildProps> }>;
    props: NoInfer<ChildProps>;
    label?: string;
  }

  let { loader, props: childProps, label = 'Loading visualization…' }: Props = $props();
  let Loaded = $state<Component<ChildProps> | null>(null);
  let error = $state('');

  $effect(() => {
    let active = true;
    error = '';
    loader()
      .then((mod) => {
        if (active) Loaded = mod.default;
      })
      .catch((err) => {
        if (active) error = err instanceof Error ? err.message : 'Failed to load visualization.';
      });
    return () => {
      active = false;
    };
  });
</script>

{#if Loaded}
  <Loaded {...childProps} />
{:else if error}
  <div class="a2ui-lazy-state" role="alert">{error}</div>
{:else}
  <div class="a2ui-lazy-state" role="status">{label}</div>
{/if}

<style>
  .a2ui-lazy-state {
    padding: var(--sp-4);
    text-align: center;
    font-size: var(--text-xs);
    color: var(--text-muted);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface-raised);
  }
</style>
