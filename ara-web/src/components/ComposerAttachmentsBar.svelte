<script lang="ts">
  import { formatAttachmentSize, type ComposerAttachment } from '../lib/attachments';
  import Icon from './Icon.svelte';

  let { attachedFiles, removeAttachment }: {
    attachedFiles: ComposerAttachment[];
    removeAttachment: (id: string) => void;
  } = $props();
</script>

{#if attachedFiles.length > 0}
  <div class="attachment-strip" role="region" aria-label="Attached files">
    {#each attachedFiles as file (file.id)}
      {#if file.kind === 'image' && file.previewUrl}
        <span class="attachment-pill attachment-pill-image" title="{file.name} ({formatAttachmentSize(file.size)})">
          <img
            class="attachment-thumb"
            src={file.previewUrl}
            alt={file.name}
            width="36"
            height="36"
          />
          <span class="attachment-meta">
            <span class="attachment-name">{file.name}</span>
            <span class="attachment-size">{formatAttachmentSize(file.size)}</span>
          </span>
          <button
            type="button"
            class="attachment-remove"
            aria-label="Remove {file.name}"
            onclick={() => removeAttachment(file.id)}
          >
            <Icon name="x" size={11} />
          </button>
        </span>
      {:else}
        <span class="attachment-pill" title="{file.name} ({formatAttachmentSize(file.size)})">
          <Icon name={file.kind === 'image' ? 'image' : 'file-text'} size={12} />
          <span class="attachment-name">{file.name}</span>
          <span class="attachment-size">{formatAttachmentSize(file.size)}</span>
          <button
            type="button"
            class="attachment-remove"
            aria-label="Remove {file.name}"
            onclick={() => removeAttachment(file.id)}
          >
            <Icon name="x" size={11} />
          </button>
        </span>
      {/if}
    {/each}
  </div>
{/if}

<style>

  .attachment-strip {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-1h);
    padding-inline-end: var(--sp-2);
  }

  .attachment-pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    max-inline-size: 16rem;
    padding: 3px var(--sp-1h) 3px var(--sp-2);
    border-radius: var(--r-full);
    background: var(--wash-hover);
    border: 1px solid var(--border-faint);
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text);
  }

  .attachment-pill-image {
    border-radius: var(--r-md);
    padding: 3px var(--sp-1h) 3px 3px;
  }

  .attachment-thumb {
    inline-size: 2.25rem;
    block-size: 2.25rem;
    border-radius: calc(var(--r-md) - 2px);
    object-fit: cover;
    background: var(--surface);
    flex-shrink: 0;
  }

  .attachment-meta {
    display: flex;
    flex-direction: column;
    min-inline-size: 0;
    line-height: 1.2;
  }

  .attachment-name {
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .attachment-size {
    color: var(--text-faint);
    font-size: 0.65rem;
    flex-shrink: 0;
  }

  .attachment-remove {
    display: inline-grid;
    place-items: center;
    inline-size: 1rem;
    block-size: 1rem;
    padding: 0;
    border: 0;
    border-radius: var(--r-full);
    background: transparent;
    color: var(--text-muted);
    cursor: pointer;
  }

  @media (hover: hover) {
    .attachment-remove:hover {
      background: var(--wash-press);
      color: var(--text);
    }
  }

  .attachment-remove:active {
    background: var(--wash-press);
    color: var(--text);
  }
  @media (pointer: coarse) {
    .attachment-remove {
      position: relative;
    }

    .attachment-remove::after {
      content: '';
      position: absolute;
      inset: -12px;
    }
  }
</style>
