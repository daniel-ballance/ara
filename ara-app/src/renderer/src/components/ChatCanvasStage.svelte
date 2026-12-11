<script lang="ts">
  import type { AraAppStore } from '../lib/appStore.svelte';
  import { navigateTabs } from '../lib/tabKeys';
  import ChatWelcome from '@ara/ui/chat/welcome';
  import AskUserCard from './AskUserCard.svelte';
  import ChatComposer from './ChatComposer.svelte';
  import ChatTranscript from './ChatTranscript.svelte';
  import TileCard from './TileCard.svelte';

  let { store }: { store: AraAppStore } = $props();
  const uid = $props.id();
  const session = $derived(store.chatWorkspaceSession);
  let tab = $state(0);
  let width = $state(0);
  let seenRev = $state(0);
  const narrow = $derived(width > 0 && width < 780);
  const disabled = $derived(Boolean(session.askUser) || !store.connected || store.loading);
  const showCanvas = $derived(store.tiles.length > 0 || narrow);
  const starters = ['List my connected tools', 'Build a live dashboard', 'Show recent activity'];
  function send(prompt: string) {
    if (!disabled) void session.send(prompt, { forwardedProps: { ara: { agent: 'console', clientId: store.viewId } } });
  }
  const freshCanvas = $derived(tab === 0 && store.canvasRev > seenRev);
  $effect(() => {
    if (store.canvasRev < seenRev || tab === 1 || !narrow) seenRev = store.canvasRev;
  });

  function select(index: number) { tab = index; }
</script>

<div class="chat-workspace" bind:clientWidth={width} data-testid="stage-chat-canvas">
  <div class="console-tabs workspace-tabs" role="tablist" tabindex="-1" aria-label="Chat and canvas"
    onkeydown={(event) => navigateTabs(event, select)}>
    {#each ['Chat', 'Canvas'] as label, index (label)}
      <button type="button" role="tab" id={`${uid}-tab-${index}`} aria-controls={`${uid}-panel-${index}`}
        aria-selected={index === tab} tabindex={index === tab ? 0 : -1} onclick={() => select(index)}>
        {label}{#if index === 1 && freshCanvas}<span class="commit-dot" role="img" aria-label="New canvas changes"></span>{/if}
      </button>
    {/each}
  </div>
  <div class="panes" class:solo={!showCanvas}>
    <section class="chat-pane" id={`${uid}-panel-0`} role={narrow ? 'tabpanel' : undefined}
      aria-labelledby={narrow ? `${uid}-tab-0` : `${uid}-chat-title`} data-current={tab === 0}>
      <header><h2 id={`${uid}-chat-title`}>Chat</h2></header>
      {#if !session.items.length && !session.streaming && !session.askUser && !store.loading}
        <div class="intro">
          <ChatWelcome title="New chat" prompts={starters} onPick={send} {disabled} />
        </div>
      {:else}
        <ChatTranscript items={session.items} streaming={session.streaming} />
      {/if}
      {#if session.askUser}
        {#key session.askUser.request_id}
          <AskUserCard prompt={session.askUser} busy={session.answering} error={session.answerError}
            onAnswer={(answers, custom, cancelled) => void session.answerAskUser(answers, custom, cancelled)} />
        {/key}
      {/if}
      <ChatComposer streaming={session.streaming} {disabled}
        onSend={send} onStop={() => void session.stop()} />
    </section>
    <section class="canvas-pane" id={`${uid}-panel-1`} role={narrow ? 'tabpanel' : undefined}
      aria-labelledby={narrow ? `${uid}-tab-1` : `${uid}-canvas-title`} data-current={tab === 1}>
      <header>
        <h2 id={`${uid}-canvas-title`}>Dynamic Canvas</h2>
        <button class="console-button" type="button" disabled={!session.threadId || !store.tiles.some((tile) => tile.exportable)}
          onclick={() => { store.saveModuleOpen = true; }}>Save</button>
      </header>
      <div class="canvas-grid">
        {#each store.tiles as tile (tile.instanceId)}
          <TileCard {tile} {store} />
        {:else}
          <p class="empty">Ask Ara to build a live view from your MCP tools</p>
        {/each}
      </div>
    </section>
  </div>
</div>

<style>
  .chat-workspace { container: chat-workspace / inline-size; display: flex; flex: 1; flex-direction: column; min-block-size: 0; }
  .workspace-tabs { display: none; }
  .panes.solo { grid-template-columns: minmax(0, 1fr); }
  .solo .canvas-pane { display: none; }
  .intro {
    display: flex;
    flex-direction: column;
    overflow-y: auto;
    min-block-size: 0;
    padding: var(--sp-3);
    margin-block-start: auto;
  }
  .intro :global(.welcome-stage) { flex: none; max-inline-size: var(--content-max); margin-inline: auto; }
  .chat-pane:has(.intro)::after { content: ''; margin-block-end: auto; }
  .chat-pane { container: chat / inline-size; }
  @container chat (width >= 42rem) {
    .chat-pane > header { display: none; }
  }
  .panes { display: grid; grid-template-columns: minmax(0, .8fr) minmax(0, 1.2fr); flex: 1; min-block-size: 0; gap: var(--sp-3); }
  .chat-pane, .canvas-pane { display: flex; flex-direction: column; min-inline-size: 0; min-block-size: 0; border: 1px solid var(--border-faint); border-radius: var(--r-lg); background: var(--surface); }
  header { display: flex; align-items: center; justify-content: space-between; gap: var(--sp-2); padding: var(--sp-3); border-block-end: 1px solid var(--border-faint); min-block-size: 3.25rem; }
  h2 { margin: 0; font-size: var(--text-sm); }
  .canvas-grid { display: grid; align-content: start; grid-template-columns: repeat(auto-fit, minmax(min(100%, 16rem), 1fr)); gap: var(--sp-3); padding: var(--sp-3); overflow-y: auto; min-block-size: 0; overscroll-behavior: contain; }
  .empty { margin: var(--sp-4) 0; color: var(--text-muted); text-align: center; }
  .commit-dot { display: inline-block; inline-size: .5em; block-size: .5em; margin-inline-start: .4em; border-radius: 50%; background: var(--accent); }
  @container chat-workspace (inline-size < 780px) {
    .workspace-tabs { display: flex; margin-block-end: var(--sp-2); }
    .panes { grid-template-columns: minmax(0, 1fr); }
    section[data-current='false'] { display: none; }
  }
</style>
