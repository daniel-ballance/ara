<script lang="ts">
  import type { DirectoryListing } from '../lib/types';
  import Icon from './Icon.svelte';

  interface Props {
    listing: DirectoryListing | null;
    loading: boolean;
    onBrowse: (path: string) => void;
  }

  let { listing, loading, onBrowse }: Props = $props();
</script>

<div class="browser-box" aria-label="Folder browser">
  <div class="browser-bar">
    <span class="browser-cwd">{listing?.path ?? 'Loading folders…'}</span>
    {#if listing?.parent}
      <button
        type="button"
        class="ghost-btn xs"
        onclick={() => listing?.parent && onBrowse(listing.parent)}
      >
        Up ↑
      </button>
    {/if}
  </div>
  {#if loading && !listing}
    <p class="browser-empty">Loading…</p>
  {:else if listing && listing.entries.length === 0}
    <p class="browser-empty">No visible subdirectories.</p>
  {:else if listing}
    <ul class="dir-list">
      {#each listing.entries as entry (entry.path)}
        <li>
          <button
            type="button"
            class="dir-item"
            onclick={() => onBrowse(entry.path)}
          >
            <Icon name={entry.isGit ? 'git-branch' : 'folder'} size={14} />
            <span class="dir-name">{entry.name}</span>
            {#if entry.isGit}
              <span class="git-tag">git</span>
            {/if}
          </button>
        </li>
      {/each}
    </ul>
  {/if}
</div>

<style>

  .browser-box {
    flex: 0 0 auto;
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    background: var(--canvas);
    display: flex;
    flex-direction: column;
    max-block-size: clamp(10rem, 42dvh, 14rem);
    overflow: clip;
  }

  .browser-bar {
    flex-shrink: 0;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    padding: var(--sp-1h) var(--sp-2h, 0.625rem);
    border-bottom: 1px solid var(--border-faint);
    background: var(--surface-raised);
  }

  .browser-cwd {
    flex: 1;
    min-inline-size: 0;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text-muted);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .browser-bar .ghost-btn {
    flex-shrink: 0;
  }

  .browser-empty {
    margin: 0;
    padding: var(--sp-3);
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .dir-list {
    flex: 1 1 auto;
    min-block-size: 0;
    list-style: none;
    margin: 0;
    padding: var(--sp-1);
    overflow-y: auto;
    overscroll-behavior-y: contain;
    scrollbar-gutter: stable;
    display: flex;
    flex-direction: column;
    gap: 1px;
  }

  .dir-item {
    all: unset;
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    inline-size: 100%;
    min-block-size: max(2rem, var(--target-size));
    box-sizing: border-box;
    padding: var(--sp-1h) var(--sp-2h, 0.625rem);
    border-radius: var(--r-sm);
    font-size: var(--text-sm);
    color: var(--text);
    cursor: pointer;
    transition: background-color var(--dur-1) var(--ease-out);
  }

  @media (hover: hover) {
    .dir-item:hover {
      background: var(--wash-hover);
    }
  }

  .dir-item:active {
    background: var(--wash-press);
  }

  .dir-item:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
  }

  .dir-name {
    flex: 1;
    min-inline-size: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .git-tag {
    flex-shrink: 0;
    font-family: var(--font-mono);
    font-size: 0.65rem;
    color: var(--accent-text);
    background: var(--accent-surface);
    padding: 0.05rem 0.35rem;
    border-radius: var(--r-full);
  }

  .ghost-btn {
    min-block-size: var(--h-control);
    block-size: var(--h-control);
    padding-inline: var(--sp-3);
    border-radius: var(--r-md);
    font-size: var(--text-sm);
    font-weight: 500;
    cursor: pointer;
    border: 1px solid var(--border);
    transition:
      background-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out),
      scale var(--dur-1) var(--ease-out);
  }

  .ghost-btn {
    background: transparent;
    color: var(--text-muted);
  }

  @media (hover: hover) {
    .ghost-btn:hover:not(:disabled) {
      background: var(--wash-hover);
      color: var(--text);
    }
  }

  .ghost-btn:active:not(:disabled) {
    background: var(--wash-press);
    color: var(--text);
  }

  .ghost-btn.xs {
    min-block-size: max(var(--h-control-sm), var(--target-size));
    block-size: auto;
    min-inline-size: var(--target-size);
    padding-inline: var(--sp-2);
    font-size: var(--text-xs);
  }

  :global(:root[data-keyboard-open='true']) .browser-box,
  :global(:root[data-vv-pinned='true']) .browser-box {
    max-block-size: 8.5rem;
  }
</style>
