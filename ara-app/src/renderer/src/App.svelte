<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import AppShell from './components/AppShell.svelte';
  import { AraAppStore } from './lib/appStore.svelte';
  import { handleDesktopShortcut } from './lib/shortcuts';

  const store = new AraAppStore();

  function handleGlobalKeydown(e: KeyboardEvent) {
    handleDesktopShortcut(e, store);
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
