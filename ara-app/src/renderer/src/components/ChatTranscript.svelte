<script lang="ts">
  import { safeMarkdown } from '@ara/ui/chat/markdown';
  import { copyTextToClipboard } from '@ara/ui/clipboard';
  import type { TranscriptItem } from '@ara/ui/protocol/events';

  type Tool = Extract<TranscriptItem, { kind: 'tool' }>;
  type Group = { kind: 'tools'; id: string; items: Tool[] } | { kind: 'item'; id: string; item: TranscriptItem };

  let { items, streaming = false, empty = '' }: {
    items: TranscriptItem[]; streaming?: boolean; empty?: string;
  } = $props();
  let log: HTMLDivElement;
  let pinned = $state(true);
  let lastTop = 0;
  let content: HTMLDivElement;
  let feedback = $state('');
  let timer: ReturnType<typeof setTimeout> | undefined;

  async function copy(value: string, what: string) {
    feedback = await copyTextToClipboard(value) ? `${what} copied` : 'Copy failed';
    clearTimeout(timer);
    timer = setTimeout(() => { feedback = ''; }, 1800);
  }

  function latest() {
    pinned = true;
    log.scrollTop = log.scrollHeight;
    lastTop = log.scrollTop;
  }

  function trackScroll() {
    // Rendering a long response can grow the log before the last scroll event
    // arrives. Only leave follow mode when the reader actually moves up.
    if (log.scrollHeight - log.scrollTop - log.clientHeight < 48) pinned = true;
    else if (log.scrollTop < lastTop) pinned = false;
    lastTop = log.scrollTop;
  }

  const groups = $derived.by(() => {
    const result: Group[] = [];
    for (const item of items) {
      const previous = result.at(-1);
      if (item.kind !== 'tool') result.push({ kind: 'item', id: `${item.kind}:${item.id}`, item });
      else if (previous?.kind === 'tools') previous.items.push(item);
      else result.push({ kind: 'tools', id: `tools:${item.id}`, items: [item] });
    }
    return result;
  });

  $effect(() => {
    // Streaming markdown and highlighted code can change height after the Svelte update.
    const observer = new ResizeObserver(() => { if (pinned) latest(); });
    observer.observe(content);
    observer.observe(log);
    return () => { observer.disconnect(); clearTimeout(timer); };
  });
</script>

{#snippet tools(rows: Tool[])}
  {#each rows as tool (tool.id)}
    <details class="tool">
      <summary><strong>{tool.name}</strong> <span>{tool.status === 'running' ? 'Running' : tool.status === 'error' ? 'Failed' : 'Done'}</span></summary>
      {#if tool.argsRaw}<pre>{tool.argsRaw}</pre>{/if}
      {#if tool.result}<pre>{tool.result}</pre>{/if}
    </details>
  {/each}
{/snippet}

<div class="reader">
  <div class="transcript" role="log" aria-label="Chat transcript" bind:this={log}
    onscroll={trackScroll}>
    <div class="content" bind:this={content}>
      {#each groups as group (group.id)}
        {#if group.kind === 'tools'}
          {#if group.items.length > 3}
            <details class="tool-group">
              <summary>{group.items.length} tool calls</summary>
              {@render tools(group.items)}
            </details>
          {:else}
            {@render tools(group.items)}
          {/if}
        {:else if group.item.kind === 'user' || group.item.kind === 'assistant'}
          {#if group.item.text}
            {@const message = group.item}
            {@const done = message.kind === 'user' || message.done}
            <article class="bubble" data-role={message.kind} aria-label={message.kind === 'user' ? 'You' : 'Ara'}>
              <div class="markdown-body" use:safeMarkdown={{
                text: message.text, done, onCopyLink: (url) => void copy(url, 'Link'),
              }}></div>
              {#if done}
                <button class="copy" type="button" onclick={() => void copy(message.text, 'Message')}>Copy</button>
              {/if}
            </article>
          {/if}
        {:else if group.item.kind === 'notice'}
          <p class="notice" data-level={group.item.level}>{group.item.text}</p>
        {/if}
      {:else}
        {#if empty}<p class="empty">{empty}</p>{/if}
      {/each}
      {#if streaming}<p class="empty">Ara is working…</p>{/if}
    </div>
  </div>
  {#if !pinned}<button type="button" class="latest" onclick={latest}>↓ Latest</button>{/if}
  {#if feedback}<span class="feedback" role="status">{feedback}</span>{/if}
</div>

<style>
  .reader { position: relative; flex: 1; min-block-size: 0; }
  .transcript { scrollbar-width: thin; scrollbar-color: var(--scroll-thumb) transparent; block-size: 100%; overflow-y: auto; overscroll-behavior: contain; padding: var(--sp-3); }
  .content { display: flex; flex-direction: column; gap: var(--sp-3); max-inline-size: var(--content-max); margin-inline: auto; }
  .bubble { overflow-wrap: anywhere; min-inline-size: 0; }
  .bubble[data-role='user'] { align-self: end; max-inline-size: 92%; text-align: end; }
  .bubble[data-role='user'] .markdown-body {
    background: var(--message-surface);
    border-radius: var(--r-xl) var(--r-xl) var(--r-sm) var(--r-xl);
    padding: var(--sp-2) var(--sp-3);
    text-align: start;
  }
  .markdown-body :global(a) { color: var(--accent-text); text-underline-offset: .2em; cursor: copy; }
  .copy, .markdown-body :global(.code-copy-btn) {
    border: none; border-radius: var(--r-sm); background: transparent;
    color: var(--text-muted); cursor: pointer; font-size: var(--text-xs); padding: var(--sp-1);
  }
  .copy:hover, .markdown-body :global(.code-copy-btn:hover) { background: var(--wash-hover); }
  .feedback, .latest {
    position: absolute; bottom: var(--sp-2); left: 50%; translate: -50% 0;
    background: var(--surface-overlay); padding: var(--sp-1h) var(--sp-3); border: 1px solid var(--border);
    border-radius: var(--r-full); box-shadow: var(--shadow-float); font-size: var(--text-xs);
  }
  .latest { cursor: pointer; }
  pre { margin: var(--sp-1) 0 0; white-space: pre-wrap; overflow-wrap: anywhere; }
  .tool span, .empty { color: var(--text-muted); font-size: var(--text-xs); }
  .tool, .tool-group { min-inline-size: 0; border: 1px solid var(--border-faint); padding: var(--sp-2); border-radius: var(--r-md); font-size: var(--text-xs); }
  .tool-group > .tool { margin-block-start: var(--sp-2); }
  .tool span { float: inline-end; }
  summary { cursor: pointer; overflow-wrap: anywhere; }
  pre { max-block-size: 12rem; overflow-y: auto; font-family: var(--font-mono); }
  .notice[data-level='error'] { color: var(--err); }
</style>
