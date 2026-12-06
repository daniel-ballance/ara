<script lang="ts">
  import type { AutonomyMode, CopilotMessage } from '../lib/appStore.svelte';

  interface Props {
    route: string;
    autonomyMode: AutonomyMode;
    selectedCount: number;
    messages: CopilotMessage[];
    streaming: boolean;
    onSend: (text: string) => void;
    onClose: () => void;
  }

  let { route, autonomyMode, selectedCount, messages, streaming, onSend, onClose }: Props = $props();
  let draft = $state('');

  function submit(e: SubmitEvent) {
    e.preventDefault();
    if (!draft.trim() || streaming) return;
    const text = draft;
    draft = '';
    onSend(text);
  }
</script>

<aside class="copilot-drawer" aria-label="Docked Copilot">
  <header class="copilot-head">
    <div class="copilot-title-row">
      <h2 class="copilot-title">Copilot</h2>
      <button type="button" class="copilot-close" onclick={onClose} aria-label="Close Copilot">
        Close
      </button>
    </div>
    <p class="copilot-ctx">
      <code>{route}</code>
      <span>{autonomyMode}</span>
      <span>{selectedCount} selected</span>
    </p>
  </header>

  <div class="copilot-log" role="log" aria-live="polite">
    {#each messages as msg (msg.id)}
      <article class="copilot-msg" data-role={msg.role}>
        <span class="copilot-role">{msg.role === 'user' ? 'Operator' : 'Ara'}</span>
        <p class="copilot-text">{msg.text || (streaming ? 'Thinking...' : '')}</p>
      </article>
    {:else}
      <p class="copilot-empty">
        Ask Ara to explain live module state, compare records, or synthesize a new view. Live module clicks run deterministically with zero LLM calls.
      </p>
    {/each}
  </div>

  <form class="copilot-form" onsubmit={submit}>
    <input
      type="text"
      class="copilot-input"
      placeholder="Ask Copilot about this module..."
      aria-label="Copilot message"
      bind:value={draft}
      disabled={streaming}
    />
    <button type="submit" class="copilot-send" disabled={streaming || !draft.trim()}>
      {streaming ? 'Streaming' : 'Send'}
    </button>
  </form>
</aside>

<style>
  .copilot-drawer {
    grid-area: copilot;
    display: flex;
    flex-direction: column;
    inline-size: 21rem;
    min-block-size: 0;
    border-inline-start: 1px solid var(--border-faint);
    background: var(--surface);
  }

  .copilot-head {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
    padding: var(--sp-3);
    border-block-end: 1px solid var(--border-faint);
  }

  .copilot-title-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }

  .copilot-title {
    margin: 0;
    font-size: var(--text-sm);
    font-weight: 600;
  }

  .copilot-close {
    padding: var(--sp-1) var(--sp-2);
    border-radius: var(--r-sm);
    border: 1px solid var(--border);
    background: transparent;
    color: var(--text-muted);
    font-size: var(--text-xs);
    cursor: pointer;
  }

  .copilot-ctx {
    margin: 0;
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-1h);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .copilot-ctx code {
    font-family: var(--font-mono);
    color: var(--text);
  }

  .copilot-log {
    flex: 1 1 auto;
    min-block-size: 0;
    overflow-y: auto;
    scrollbar-gutter: stable;
    overscroll-behavior: contain;
    padding: var(--sp-3);
    display: flex;
    flex-direction: column;
    gap: var(--sp-2h);
  }

  .copilot-msg {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
    padding: var(--sp-2) var(--sp-2h);
    border-radius: var(--r-md);
    border: 1px solid var(--border-faint);
    background: var(--surface-raised);
  }

  .copilot-msg[data-role='user'] {
    background: var(--accent-surface);
    border-color: var(--accent-border);
  }

  .copilot-role {
    font-size: var(--text-2xs);
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-muted);
  }

  .copilot-text {
    margin: 0;
    font-size: var(--text-xs);
    line-height: 1.5;
    white-space: pre-wrap;
  }

  .copilot-empty {
    margin: 0;
    font-size: var(--text-xs);
    color: var(--text-muted);
    line-height: 1.5;
  }

  .copilot-form {
    display: flex;
    gap: var(--sp-1h);
    padding: var(--sp-2h);
    border-block-start: 1px solid var(--border-faint);
  }

  .copilot-input {
    flex: 1 1 auto;
    min-inline-size: 0;
    padding: var(--sp-1h) var(--sp-2);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--bg);
    font-size: var(--text-xs);
  }

  .copilot-send {
    padding: var(--sp-1h) var(--sp-2h);
    border-radius: var(--r-md);
    border: 1px solid var(--accent);
    background: var(--accent);
    color: var(--accent-ink);
    font-size: var(--text-xs);
    font-weight: 500;
    cursor: pointer;
  }

  .copilot-send:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }
</style>
