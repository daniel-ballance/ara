<script lang="ts">
  import Icon from '../Icon.svelte';

  // Place immediately before the toolbar. A wide stage always shows its tools.
  let { label }: { label: string } = $props();
  let open = $state(false);
</script>

<button type="button" class="icon-btn tools-toggle" aria-label={label}
  aria-expanded={open} onclick={() => { open = !open; }}>
  <Icon name={open ? 'x' : 'ellipsis'} size={18} />
</button>

<style>
  .tools-toggle { display: none; }
  @container stage (inline-size < 40rem) {
    .tools-toggle {
      display: inline-grid;
      flex: none;
      inline-size: 2.75rem;
      block-size: 2.75rem;
      margin-inline-start: auto;
    }
    .tools-toggle[aria-expanded='false'] + :global(*) { display: none; }
  }
</style>
