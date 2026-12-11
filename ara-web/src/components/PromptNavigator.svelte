<script lang="ts">
  import { tick } from 'svelte';
  import { attachBackdropLightDismiss, isCoarsePointer } from '../lib/sheet';
  import { findPrompts, type TurnNavigation } from '../lib/transcriptTurns';
  import Icon from './Icon.svelte';

  let { title, navigation }: { title: string; navigation: TurnNavigation } = $props();
  let dialog: HTMLDialogElement;
  let search: HTMLInputElement;
  let query = $state('');
  let open = $state(false);
  const matches = $derived(open ? findPrompts(navigation.turns, query) : []);

  $effect(() => attachBackdropLightDismiss(dialog));

  async function show() {
    query = '';
    open = true;
    await tick();
    if (!dialog?.isConnected) return;
    dialog.showModal();
    if (!isCoarsePointer()) search.focus();
    dialog.querySelector('[aria-current]')?.scrollIntoView({ block: 'nearest' });
  }

  function jump(anchor: string) {
    dialog.close();
    navigation.jump(anchor);
  }
</script>

<h1 class="thread-title">
  <button class="trigger" type="button" aria-haspopup="dialog" onclick={show}
    aria-label="{title}, find a prompt in this conversation" title="Find a prompt in this conversation">
    <span>{title}</span><Icon name="chevron-down" size={13} />
  </button>
</h1>

<dialog bind:this={dialog} class="modal-dialog mobile-sheet" aria-label="Conversation prompts"
  closedby="any" onclose={() => { open = false; }}>
  <header>
    <h2>Jump to a prompt</h2>
    <button type="button" class="icon-btn" aria-label="Close" onclick={() => dialog.close()}>
      <Icon name="x" size={16} />
    </button>
  </header>
  <input type="search" placeholder="Search your prompts…" aria-label="Search your prompts" bind:this={search}
    bind:value={query} onkeydown={(event) => {
      if (event.key === 'Enter' && !event.isComposing && matches.length) {
        event.preventDefault();
        jump(matches[0].anchorId);
      }
    }} />
  <div class="results">
    {#each matches as turn (turn.id)}
      <button type="button" aria-current={navigation.active === turn.anchorId ? 'true' : undefined}
        onclick={() => jump(turn.anchorId)}>
        <span>{turn.index + 1}</span>{turn.preview}
      </button>
    {:else}
      <p role="status">No matching prompts</p>
    {/each}
  </div>
</dialog>

<style>
  button { display: flex; align-items: center; border: none; background: transparent; cursor: pointer; }
  .trigger {
    gap: var(--sp-1);
    padding: 0;
    min-block-size: 0;
    min-inline-size: 0;
    max-inline-size: 100%;
    font: inherit;
    color: inherit;
    position: relative;
  }
  .trigger::before { content: ''; position: absolute; inset: -.75rem 0; }
  @container workspace (inline-size < 34rem) {
    .trigger::before { inset-block: -.4rem -1.25rem; }
  }
  .trigger span { text-overflow: ellipsis; white-space: nowrap; overflow: hidden; }
  .trigger :global(svg) { flex: none; }
  .trigger:focus-visible { outline-offset: -2px; }
  .trigger:hover { color: var(--accent-text); }
  dialog { text-align: start; white-space: normal; font: var(--text-base)/1.45 var(--font-sans); }
  header { display: flex; align-items: center; justify-content: space-between; padding: var(--sp-2) var(--sp-3); }
  h2 { font-size: var(--text-md); }
  input {
    flex: none;
    margin-inline: var(--sp-3);
    padding: var(--sp-2) var(--sp-3);
    background: var(--canvas);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: var(--r-md);
  }
  .results { overflow-y: auto; overscroll-behavior: contain; padding: var(--sp-2); }
  .results button {
    gap: var(--sp-3);
    padding: var(--sp-3);
    inline-size: 100%;
    border-radius: var(--r-md);
    text-align: start;
    overflow-wrap: anywhere;
  }
  .results span { flex: none; color: var(--text-muted); font: var(--text-xs) var(--font-mono); }
  .results button[aria-current] { background: var(--accent-surface); }
  .results button:is(:hover, :focus-visible) { background: var(--wash-hover); }
  p { color: var(--text-muted); text-align: center; }
</style>
