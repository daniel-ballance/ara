<script lang="ts">
  import type { RecentChat } from '../lib/appTypes';

  let { chats, active, onOpen }: {
    chats: RecentChat[]; active: string | null; onOpen: (threadId: string) => void;
  } = $props();
</script>

<section aria-label="Recent chats">
  <h2>Chats</h2>
  <ul>
    {#each chats as chat (chat.session_id)}
      <li><button type="button" aria-current={active === chat.session_id ? 'page' : undefined}
        onclick={() => onOpen(chat.session_id)}>{chat.title || 'Untitled chat'}</button></li>
    {:else}
      <li class="empty">No recent chats</li>
    {/each}
  </ul>
</section>

<style>
  h2 { margin: 0 0 var(--sp-1); color: var(--text-muted); font-size: var(--text-xs); }
  ul { display: grid; list-style: none; margin: 0; padding: 0; }
  button { display: block; inline-size: 100%; text-align: start; text-overflow: ellipsis; white-space: nowrap; overflow: hidden; background: transparent; border: 1px solid transparent; border-radius: var(--r-md); padding: var(--sp-2); cursor: pointer; font-size: var(--text-sm); }
  button:hover, button[aria-current='page'] { background: var(--surface-raised); }
  button[aria-current='page'] { border-color: var(--accent); }
  .empty { color: var(--text-muted); font-size: var(--text-xs); padding: var(--sp-2); }
</style>
