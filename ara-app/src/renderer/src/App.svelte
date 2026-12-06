<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import AppShell from './components/AppShell.svelte';
  import { AraAppStore } from './lib/appStore.svelte';

  const store = new AraAppStore();

  function handleGlobalKeydown(e: KeyboardEvent) {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      store.omnibarOpen = !store.omnibarOpen;
    }
  }

  onMount(() => {
    window.addEventListener('keydown', handleGlobalKeydown);
    void store.bootstrap();
  });

  onDestroy(() => {
    window.removeEventListener('keydown', handleGlobalKeydown);
    store.destroy();
  });
</script>

<AppShell {store} />
