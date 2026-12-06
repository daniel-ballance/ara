<script lang="ts">
  import { tick } from 'svelte';
  import type { TranscriptItem } from '@ara/ui/protocol/events';

  type Tool = Extract<TranscriptItem, { kind: 'tool' }>;
  type Group = { kind: 'tools'; id: string; items: Tool[] } | { kind: 'item'; id: string; item: TranscriptItem };

  let { items, streaming = false, empty = '' }: {
    items: TranscriptItem[]; streaming?: boolean; empty?: string;
  } = $props();
  let log: HTMLDivElement;
  let pinned = true;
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
    if (groups.length && pinned && log) void tick().then(() => { if (log && pinned) log.scrollTop = log.scrollHeight; });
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

<div class="transcript" role="log" aria-label="Chat transcript" bind:this={log}
  onscroll={() => { pinned = log.scrollHeight - log.scrollTop - log.clientHeight < 48; }}>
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
        <article class="bubble" data-role={group.item.kind}>
          <small>{group.item.kind === 'user' ? 'You' : 'Ara'}</small>
          <p>{group.item.text}</p>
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

<style>
  .transcript {
    display: flex;
    flex: 1;
    flex-direction: column;
    gap: var(--sp-2);
    min-block-size: 0;
    overflow-y: auto;
    overscroll-behavior: contain;
    padding: var(--sp-3);
  }
  .bubble { max-inline-size: 92%; padding: var(--sp-2) var(--sp-3); border-radius: var(--r-lg); background: var(--surface-raised); }
  .bubble[data-role='user'] { align-self: end; background: var(--accent-surface, var(--surface-raised)); border: 1px solid var(--border); }
  .bubble[data-role='assistant'] { align-self: start; }
  .bubble p, pre { margin: var(--sp-1) 0 0; white-space: pre-wrap; overflow-wrap: anywhere; }
  small, .tool span, .empty { color: var(--text-muted); font-size: var(--text-xs); }
  .tool, .tool-group { min-inline-size: 0; border: 1px solid var(--border-faint); padding: var(--sp-2); border-radius: var(--r-md); font-size: var(--text-xs); }
  .tool-group > .tool { margin-block-start: var(--sp-2); }
  .tool span { float: inline-end; }
  summary { cursor: pointer; overflow-wrap: anywhere; }
  pre { max-block-size: 12rem; overflow-y: auto; font-family: var(--font-mono); }
  .notice[data-level='error'] { color: var(--err); }
</style>
