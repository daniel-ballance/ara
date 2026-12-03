<script lang="ts">
  import { safeMarkdown } from '../lib/markdown';
  import Icon from './Icon.svelte';

  interface Props {
    role: 'user' | 'assistant';
    text: string;
    done?: boolean;
    perfRunId?: string;
    onReusePrompt?: (text: string) => void;
    onCopied?: (msg: string) => void;
  }

  let { role, text, done = true, perfRunId, onReusePrompt, onCopied }: Props = $props();

  let copied = $state(false);

  function copyMessage() {
    if (!navigator.clipboard?.writeText) return;
    void navigator.clipboard.writeText(text).then(() => {
      copied = true;
      onCopied?.('Message copied');
      window.setTimeout(() => {
        copied = false;
      }, 1500);
    });
  }
</script>

{#if role === 'user'}
  <article
    class="msg-row msg-user-row"
    data-timeline-row-kind="message"
    data-message-role="user"
    aria-label="Your message"
  >
    <span class="visually-hidden">You</span>
    <div class="user-bubble" data-user-message-bubble="">
      <div
        class="markdown-body user-markdown"
        use:safeMarkdown={{ text, done: true, onCopied }}
      ></div>
    </div>
    <div class="msg-actions msg-actions-user">
      <button
        type="button"
        class="icon-btn"
        onclick={copyMessage}
        aria-label="Copy message"
        title="Copy"
      >
        <Icon name={copied ? 'check' : 'copy'} size={13} />
      </button>
      {#if onReusePrompt}
        <button
          type="button"
          class="icon-btn"
          onclick={() => onReusePrompt(text)}
          aria-label="Reuse in composer"
          title="Reuse in composer"
        >
          <Icon name="corner-down-left" size={13} />
        </button>
      {/if}
    </div>
  </article>
{:else}
  <article
    class="msg-row msg-assistant-row"
    data-timeline-row-kind="message"
    data-message-role="assistant"
    aria-label="Ara response"
  >
    <span class="visually-hidden">Ara</span>
    <div
      class="markdown-body chat-markdown"
      use:safeMarkdown={{ text, done, onCopied, perfRunId }}
    ></div>
    {#if done && text.trim()}
      <div class="msg-actions msg-actions-assistant">
        <button
          type="button"
          class="icon-btn"
          onclick={copyMessage}
          aria-label="Copy markdown response"
          title="Copy markdown"
        >
          <Icon name={copied ? 'check' : 'copy'} size={13} />
        </button>
      </div>
    {/if}
  </article>
{/if}

<style>
  .msg-row {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
  }

  .msg-user-row {
    align-items: flex-end;
  }

  .user-bubble {
    max-inline-size: min(92%, 38rem);
    min-inline-size: 0;
    overflow-x: hidden;
    padding: var(--sp-2) var(--sp-3h);
    background: var(--message-surface);
    border: 0;
    border-radius: var(--r-xl);
    border-end-end-radius: var(--r-sm);
    font-size: var(--text-md);
    line-height: 1.5;
    color: var(--text);
  }

  .user-markdown {
    min-inline-size: 0;
    font-size: var(--text-md);
    line-height: 1.5;
    overflow-wrap: break-word;
  }

  .user-markdown :global(> :first-child) {
    margin-block-start: 0;
  }

  .user-markdown :global(> :last-child) {
    margin-block-end: 0;
  }

  .user-markdown :global(p) {
    margin-block: 0.45em;
  }

  .user-markdown :global(pre),
  .user-markdown :global(.code-block) {
    margin-block: var(--sp-2);
  }

  .msg-assistant-row {
    align-items: stretch;
  }

  .msg-actions {
    display: flex;
    align-items: center;
    gap: 2px;
    opacity: 0;
    transition: opacity var(--dur-1) var(--ease-out);
  }

  .msg-actions-user {
    justify-content: flex-end;
  }

  .msg-actions-assistant {
    justify-content: flex-start;
  }

  .msg-row:is(:hover, :focus-within) .msg-actions {
    opacity: 1;
  }

  @media (pointer: coarse) {
    .msg-actions {
      opacity: 0.75;
    }
  }
</style>
