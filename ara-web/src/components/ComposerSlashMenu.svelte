<script lang="ts">
  import type { CommandSpec } from '../lib/types';
  import Icon from './Icon.svelte';

  let {
    fileSuggestions, slashSuggestions, activeFileIdx = $bindable(), activeSlashIdx = $bindable(),
    coarsePointer, applyFileMention, applySlash,
  }: {
    fileSuggestions: string[];
    slashSuggestions: CommandSpec[];
    activeFileIdx: number;
    activeSlashIdx: number;
    coarsePointer: boolean;
    applyFileMention: (path: string) => void;
    applySlash: (cmd: CommandSpec, executeDirectly: boolean) => void;
  } = $props();
</script>

{#if fileSuggestions.length > 0}
  <div class="slash-popover" id="prompt-suggestions" role="listbox" aria-label="Workspace files">
    {#each fileSuggestions as relPath, idx (relPath)}
      <button
        type="button"
        role="option"
        id={`prompt-option-${idx}`}
        aria-selected={idx === activeFileIdx}
        class="slash-row"
        data-active={idx === activeFileIdx}
        onmouseenter={() => {
          if (!coarsePointer) activeFileIdx = idx;
        }}
        onclick={() => applyFileMention(relPath)}
      >
        <Icon name="file-text" size={13} />
        <span class="slash-name slash-file-name">@{relPath}</span>
      </button>
    {/each}
  </div>
{:else if slashSuggestions.length > 0}
  <div class="slash-popover" id="prompt-suggestions" role="listbox" aria-label="Slash commands">
    {#each slashSuggestions as cmd, idx (cmd.name)}
      <button
        type="button"
        role="option"
        id={`prompt-option-${idx}`}
        aria-selected={idx === activeSlashIdx}
        class="slash-row"
        data-active={idx === activeSlashIdx}
        onmouseenter={() => {
          if (!coarsePointer) activeSlashIdx = idx;
        }}
        onclick={() => applySlash(cmd, true)}
      >
        <span class="slash-name slash-cmd-name">{cmd.name}</span>
        {#if cmd.description}
          <span class="slash-desc">{cmd.description}</span>
        {/if}
      </button>
    {/each}
  </div>
{/if}

<style>
  .slash-popover {
    max-block-size: min(18rem, calc(var(--vv-height, 100dvh) - 11rem));
    overflow: auto;
    overscroll-behavior-y: contain;
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface-overlay);
    box-shadow: var(--shadow-pop);
    padding: var(--sp-1);
    display: flex;
    flex-direction: column;
    gap: 1px;
  }
  :global(:is(:root:is([data-keyboard-open='true'], [data-vv-pinned='true']), .app-shell[data-keyboard-open='true'])) .slash-popover {
    max-block-size: clamp(
      3rem,
      calc(var(--vv-height, 100dvh) - 8.5rem - env(safe-area-inset-top, 0px)),
      18rem
    );
  }

  .slash-row {
    flex-shrink: 0;
    min-inline-size: 0;
    display: flex;
    align-items: center;
    gap: var(--sp-3);
    min-block-size: var(--h-row);
    padding-inline: var(--sp-2);
    border: 0;
    border-radius: var(--r-sm);
    background: transparent;
    text-align: start;
    cursor: pointer;
  }

  .slash-row[data-active='true'] {
    background: var(--wash-hover);
  }

  @media (hover: hover) {
    .slash-row:hover {
      background: var(--wash-hover);
    }
  }

  .slash-row:active {
    background: var(--wash-press);
  }

  .slash-name {
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--accent-text);
    white-space: nowrap;
  }

  .slash-cmd-name {
    flex-shrink: 0;
  }

  .slash-file-name {
    flex: 1;
    min-inline-size: 0;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .slash-desc {
    flex: 1;
    min-inline-size: 0;
    font-size: var(--text-xs);
    color: var(--text-muted);
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }
</style>
