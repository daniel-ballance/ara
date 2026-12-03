<script lang="ts">
  import { formatAttachmentSize } from '../lib/attachments';
  import { safeMarkdown } from '../lib/markdown';
  import { attachBackdropLightDismiss } from '../lib/timeline';
  import type { UserAttachmentPreview } from '../lib/types';
  import Icon from './Icon.svelte';

  interface Props {
    role: 'user' | 'assistant';
    text: string;
    attachments?: UserAttachmentPreview[];
    done?: boolean;
    perfRunId?: string;
    onReusePrompt?: (text: string) => void;
    onCopied?: (msg: string) => void;
  }

  let { role, text, attachments = [], done = true, perfRunId, onReusePrompt, onCopied }: Props =
    $props();

  let copied = $state(false);
  let previewImage = $state<{ src: string; name: string } | null>(null);
  let lightboxEl: HTMLDialogElement | undefined = $state();

  $effect(() => {
    if (!lightboxEl) return;
    return attachBackdropLightDismiss(lightboxEl);
  });

  function openLightbox(att: UserAttachmentPreview) {
    if (!att.dataUrl) return;
    previewImage = { src: att.dataUrl, name: att.name };
    queueMicrotask(() => {
      if (lightboxEl && !lightboxEl.open) {
        lightboxEl.showModal();
      }
    });
  }

  function closeLightbox() {
    if (lightboxEl?.open) {
      lightboxEl.close();
    }
    previewImage = null;
  }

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
      {#if attachments.length > 0}
        <ul class="user-attachments" aria-label="Message attachments">
          {#each attachments as att, idx (`${att.name}-${idx}`)}
            <li>
              {#if att.kind === 'image' && att.dataUrl}
                <button
                  type="button"
                  class="user-attach-image-btn"
                  aria-label="Preview image {att.name}"
                  onclick={() => openLightbox(att)}
                >
                  <img
                    class="user-attach-image"
                    src={att.dataUrl}
                    alt={att.name}
                    width="192"
                    height="128"
                    loading="lazy"
                  />
                </button>
              {:else}
                <span class="user-attach-file" title="{att.name} ({att.mimeType})">
                  <Icon name={att.kind === 'image' ? 'image' : 'file-text'} size={13} />
                  <span class="user-attach-file-name">{att.name}</span>
                  {#if att.sizeBytes}
                    <span class="user-attach-file-size">{formatAttachmentSize(att.sizeBytes)}</span>
                  {/if}
                </span>
              {/if}
            </li>
          {/each}
        </ul>
      {/if}
      {#if text.trim()}
        <div
          class="markdown-body user-markdown"
          use:safeMarkdown={{ text, done: true, onCopied }}
        ></div>
      {/if}
    </div>
    <div class="msg-actions msg-actions-user">
      {#if text.trim()}
        <button
          type="button"
          class="icon-btn"
          onclick={copyMessage}
          aria-label="Copy message"
          title="Copy"
        >
          <Icon name={copied ? 'check' : 'copy'} size={13} />
        </button>
      {/if}
      {#if onReusePrompt && text.trim()}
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

  {#if previewImage}
    <dialog
      bind:this={lightboxEl}
      class="image-lightbox"
      {...{ closedby: 'any' } as Record<string, string>}
      aria-label="Image preview: {previewImage.name}"
      onclose={() => {
        previewImage = null;
      }}
    >
      <div class="lightbox-frame">
        <div class="lightbox-header">
          <span class="lightbox-title">{previewImage.name}</span>
          <button
            type="button"
            class="icon-btn"
            onclick={closeLightbox}
            aria-label="Close image preview"
          >
            <Icon name="x" size={16} />
          </button>
        </div>
        <img
          class="lightbox-img"
          src={previewImage.src}
          alt={previewImage.name}
          width="1200"
          height="800"
        />
      </div>
    </dialog>
  {/if}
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
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
  }

  .user-attachments {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-2);
  }

  .user-attach-image-btn {
    padding: 0;
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface);
    overflow: hidden;
    cursor: zoom-in;
    display: block;
    line-height: 0;
    transition: border-color var(--dur-1) var(--ease-out);
  }

  .user-attach-image-btn:hover {
    border-color: var(--ring);
  }

  .user-attach-image-btn:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: 2px;
  }

  .user-attach-image {
    display: block;
    max-inline-size: 14rem;
    max-block-size: 10rem;
    inline-size: auto;
    block-size: auto;
    object-fit: cover;
  }

  .user-attach-file {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    max-inline-size: 18rem;
    padding: var(--sp-1) var(--sp-2);
    border-radius: var(--r-md);
    background: var(--surface);
    border: 1px solid var(--border-faint);
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    color: var(--text);
  }

  .user-attach-file-name {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .user-attach-file-size {
    color: var(--text-faint);
    font-size: var(--text-2xs);
    flex-shrink: 0;
  }

  .image-lightbox {
    padding: 0;
    border: 1px solid var(--border);
    border-radius: var(--r-xl);
    background: var(--surface-overlay);
    color: var(--text);
    max-inline-size: min(92vw, 70rem);
    max-block-size: 90dvh;
    box-shadow: var(--shadow-pop);
    overflow: hidden;
  }

  .image-lightbox::backdrop {
    background: color-mix(in oklab, black 68%, transparent);
    backdrop-filter: blur(4px);
  }

  .lightbox-frame {
    display: flex;
    flex-direction: column;
    max-block-size: 90dvh;
  }

  .lightbox-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-3);
    padding: var(--sp-2) var(--sp-3);
    border-block-end: 1px solid var(--border-faint);
  }

  .lightbox-title {
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    color: var(--text-muted);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .lightbox-img {
    display: block;
    max-inline-size: 100%;
    max-block-size: calc(90dvh - 3.25rem);
    inline-size: auto;
    block-size: auto;
    object-fit: contain;
    margin: auto;
    padding: var(--sp-2);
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
