<script lang="ts">
  import Icon from './Icon.svelte';
  import { formatPrettyModel } from '../lib/format';
  import { makeMonogram } from '../lib/format';
  import type { WorkbenchStore } from '../lib/stores/workbench.svelte';

  let { store, empty, isActiveScratch, onSignIn, handleSubmitPrompt }: {
    store: WorkbenchStore;
    empty: boolean;
    isActiveScratch: boolean;
    onSignIn: () => void;
    handleSubmitPrompt: (text: string) => void;
  } = $props();

  const STARTER_PROMPTS = [
    'Summarize the repository layout and key entry points.',
    'Run the test suite and report any failures.',
    'Show me a live A2UI status card of this workspace.',
  ];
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
  <section class="welcome-stage" aria-label="Getting started">
    <div class="welcome-copy">
      <span class="welcome-mark" aria-hidden="true">
        {isActiveScratch ? '✦' : makeMonogram(store.workspaceName)}
      </span>
      <h2>{store.workspaceName}</h2>
      <p>
        <span class="welcome-model">{formatPrettyModel(store.modelLabel, store.modelDisplayName)}</span>
        {#if store.gitBranch && store.projectMode !== 'chat'}
          · <code>{store.gitBranch}</code>
        {/if}
      </p>
    </div>
    <div class="starter-list">
      {#each (starters.length ? starters : STARTER_PROMPTS) as prompt}
        <button
          type="button"
          class="starter-row"
          disabled={store.isRunning}
          onclick={() => handleSubmitPrompt(prompt)}
        >
          <span class="starter-label">{prompt}</span>
          <span class="starter-enter" aria-hidden="true">
            <Icon name="chevron-right" size={15} />
          </span>
        </button>
      {/each}
    </div>
  </section>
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

  .welcome-stage {
    padding-block: var(--sp-3) var(--sp-2);
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: var(--sp-4);
  }

  @container workspace (inline-size < 34rem) {
    .welcome-stage {
      padding-block: var(--sp-2) var(--sp-2);
      gap: var(--sp-3);
    }
  }

  @media (max-height: 46rem) {
    .welcome-stage {
      padding-block: var(--sp-2) var(--sp-2);
    }
  }

  .welcome-copy {
    display: flex;
    flex-direction: column;
    align-items: center;
    text-align: center;
  }

  .welcome-mark {
    inline-size: 2.25rem;
    block-size: 2.25rem;
    margin-block-end: var(--sp-2h);
    border-radius: var(--r-lg);
    background: var(--accent-surface);
    border: 1px solid var(--accent-border);
    color: var(--accent-text);
    display: grid;
    place-items: center;
    font-size: var(--text-sm);
    font-weight: 700;
  }

  .welcome-copy h2 {
    font-size: var(--text-xl);
    font-weight: 600;
    color: var(--text);
  }

  .welcome-copy p {
    margin: var(--sp-1) 0 0;
    font-size: var(--text-sm);
    color: var(--text-muted);
  }

  .welcome-model {
    font-weight: 500;
    color: var(--text);
  }

  .welcome-copy code {
    font-family: var(--font-mono);
    font-size: 0.9em;
    color: var(--text);
  }

  .starter-list {
    inline-size: 100%;
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: var(--sp-2);
  }

  @container workspace (inline-size >= 40rem) {
    .starter-list {
      grid-template-columns: repeat(3, minmax(0, 1fr));
    }
  }

  .starter-row {
    inline-size: 100%;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    min-block-size: max(2.65rem, var(--target-size));
    padding: var(--sp-2) var(--sp-3);
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface);
    color: var(--text);
    font-size: var(--text-xs);
    line-height: 1.4;
    text-align: start;
    cursor: pointer;
    transition:
      background-color var(--dur-1) var(--ease-out),
      border-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out),
      scale var(--dur-1) var(--ease-out);
  }

  .starter-label {
    min-inline-size: 0;
  }

  .starter-enter {
    display: grid;
    place-items: center;
    flex-shrink: 0;
    color: var(--icon-muted);
    opacity: 0.72;
    transition:
      opacity var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  @media (hover: hover) {
    .starter-row:hover:not(:disabled) {
      background: var(--surface-raised);
      border-color: var(--border-strong);
    }

    .starter-row:hover:not(:disabled) .starter-enter {
      opacity: 1;
      color: var(--text);
    }
  }

  .starter-row:focus-visible .starter-enter {
    opacity: 1;
    color: var(--text);
  }

  .starter-row:active:not(:disabled) {
    background: var(--wash-press);
    border-color: var(--border-strong);
  }

  .starter-row:active:not(:disabled) .starter-enter {
    opacity: 1;
    color: var(--text);
  }

  @media (prefers-reduced-motion: no-preference) {
    .starter-row:active:not(:disabled) {
      scale: 0.99;
    }
  }
</style>
