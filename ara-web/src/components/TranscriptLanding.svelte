<script lang="ts">
  import Icon from './Icon.svelte';
  import ChatWelcome from '@ara/ui/chat/welcome';
  import type { WorkbenchStore } from '../lib/stores/workbench.svelte';

  let { store, empty, isActiveScratch, compact, onSignIn, handleSubmitPrompt }: {
    store: WorkbenchStore;
    empty: boolean;
    compact: boolean;
    isActiveScratch: boolean;
    onSignIn: () => void;
    handleSubmitPrompt: (text: string) => void;
  } = $props();

  const STARTER_PROMPTS = [
    'Map the codebase and its entry points',
    'Run the tests and explain any failures',
    'Show a live workspace status card',
  ];
  const CHAT_PROMPTS = [
    'Help me brainstorm ideas',
    'Walk me through a decision',
    'Help me plan my week',
  ];
  const chat = $derived(isActiveScratch || store.projectMode === 'chat');
  const starters = $derived(store.customizations.starterPrompts);
</script>

{#if store.authRequired || (!store.connected && store.connectionError)}
  <section class="status-banner" role="alert">
    <div class="status-banner-icon">
      <Icon name={store.authRequired ? 'key-round' : 'triangle-alert'} size={16} />
    </div>
    <div class="status-banner-copy">
      <h2>{store.authRequired ? 'Authentication required' : 'Server disconnected'}</h2>
      <p>{store.authRequired ? (store.authToken ? "The server rejected this token." : "Enter your server token to connect.") : store.connectionError}</p>
    </div>
    <div class="status-banner-actions">
      {#if store.authRequired}
        <button
          type="button"
          class="btn btn-primary btn-sm"
          onclick={onSignIn}
        >
          Sign in
        </button>
      {/if}
      <button type="button" class="btn btn-sm" onclick={() => void store.connect()}>
        <Icon name="refresh-cw" size={13} />
        <span>Retry</span>
      </button>
    </div>
  </section>
{/if}

{#if empty && store.connected}
  <ChatWelcome
    title={isActiveScratch ? 'New chat' : store.workspaceName}
    branch={chat ? null : store.gitBranch}
    prompts={starters.length ? starters : chat ? CHAT_PROMPTS : STARTER_PROMPTS}
    {compact}
    disabled={store.isRunning}
    onPick={handleSubmitPrompt}
  />
{/if}

<style>

  .status-banner {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--sp-3);
    padding: var(--sp-3) var(--sp-4);
    border-radius: var(--r-lg);
    background: var(--error-surface);
  }

  .status-banner-icon {
    display: grid;
    place-items: center;
    color: var(--err-text);
  }

  .status-banner-copy {
    flex: 1;
    min-inline-size: 12rem;
  }

  .status-banner-copy h2 {
    font-size: var(--text-sm);
    color: var(--err-text);
  }

  .status-banner-copy p {
    margin: 2px 0 0;
    font-size: var(--text-xs);
    color: var(--text);
  }

  .status-banner-actions {
    display: flex;
    gap: var(--sp-2);
  }
</style>
