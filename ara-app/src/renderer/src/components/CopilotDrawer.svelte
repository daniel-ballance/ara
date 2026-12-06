<script lang="ts">
  import type { AraAppStore } from '../lib/appStore.svelte';
  import AskUserCard from './AskUserCard.svelte';
  import ChatComposer from './ChatComposer.svelte';
  import ChatTranscript from './ChatTranscript.svelte';
  import ContextChips from './ContextChips.svelte';

  let { store }: { store: AraAppStore } = $props();
  const session = $derived(store.codriverSession);
</script>

<aside class="copilot-drawer" aria-label="Docked Copilot">
  <header>
    <div class="title-row">
      <h2>Copilot</h2>
      <button type="button" class="console-button" onclick={() => { store.copilotOpen = false; }}>Close</button>
    </div>
    <ContextChips chips={store.codriverContext.chips} />
  </header>
  <ChatTranscript items={session.items} streaming={session.streaming} empty="Ask Ara about this module." />
  {#if session.askUser}
    {#key session.askUser.request_id}
      <AskUserCard prompt={session.askUser} busy={session.answering} error={session.answerError}
        onAnswer={(answers, custom, cancelled) => void session.answerAskUser(answers, custom, cancelled)} />
    {/key}
  {/if}
  <ChatComposer label="Copilot message" streaming={session.streaming} disabled={Boolean(session.askUser) || store.loading}
    onSend={(prompt) => void store.sendCopilotPrompt(prompt)} onStop={() => void session.stop()} />
</aside>

<style>
  .copilot-drawer {
    grid-area: copilot;
    display: flex;
    flex-direction: column;
    inline-size: min(23rem, 92vi);
    min-block-size: 0;
    border-inline-start: 1px solid var(--border-faint);
    background: var(--surface);
  }
  header { display: grid; gap: var(--sp-2); padding: var(--sp-3); border-block-end: 1px solid var(--border-faint); }
  .title-row { display: flex; justify-content: space-between; align-items: center; }
  h2 { margin: 0; font-size: var(--text-sm); }
</style>
