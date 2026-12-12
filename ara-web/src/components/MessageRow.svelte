<script lang="ts">
  import { onDestroy } from 'svelte';
  import { formatAttachmentSize } from '../lib/attachments';
  import { copyTextToClipboard } from '../lib/format';
  import { safeMarkdown } from '../lib/markdown';
  import { attachBackdropLightDismiss } from '../lib/sheet';
  import type { UserAttachmentPreview } from '../lib/types';
  import Icon from './Icon.svelte';

  interface Props {
    role: 'user' | 'assistant';
    text: string;
    attachments?: UserAttachmentPreview[];
    done?: boolean;
    perfRunId?: string;
    timestamp?: number | string | null;
    onReusePrompt?: (text: string) => void;
    onFork?: () => void;
    onCopied?: (msg: string) => void;
  }

  let {
    role,
    text,
    attachments = [],
    done = true,
    perfRunId,
    timestamp = null,
    onReusePrompt,
    onFork,
    onCopied,
  }: Props = $props();

  const formattedTime = $derived.by((): { label: string; iso: string } | null => {
    if (timestamp === null || timestamp === undefined || timestamp === '') return null;
    const ms = typeof timestamp === 'number' ? timestamp : Date.parse(timestamp);
    // Guard against invalid dates or tiny synthetic epoch numbers used in unit tests.
    if (!Number.isFinite(ms) || ms < 946_684_800_000) return null;
    const d = new Date(ms);
    const now = new Date();
    const sameDay =
      d.getFullYear() === now.getFullYear() &&
      d.getMonth() === now.getMonth() &&
      d.getDate() === now.getDate();
    const label = sameDay
      ? d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
      : d.toLocaleDateString(undefined, {
          month: 'short',
          day: 'numeric',
          hour: 'numeric',
          minute: '2-digit',
        });
    return { label, iso: d.toISOString() };
  });

  let actionsOpen = $state(false);
  let copyState = $state<'idle' | 'copied' | 'failed'>('idle');
  let copyTimer: number | null = null;
  let previewImage = $state<{ src: string; name: string } | null>(null);
  let lightboxEl: HTMLDialogElement | undefined = $state();

  $effect(() => {
    if (!lightboxEl) return;
    return attachBackdropLightDismiss(lightboxEl);
  });

  onDestroy(() => {
    if (copyTimer !== null) window.clearTimeout(copyTimer);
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

  async function copyMessage() {
    const ok = await copyTextToClipboard(text);
    copyState = ok ? 'copied' : 'failed';
    onCopied?.(ok ? 'Message copied' : 'Copy failed');
    if (copyTimer !== null) window.clearTimeout(copyTimer);
    copyTimer = window.setTimeout(
      () => {
        copyState = 'idle';
        copyTimer = null;
      },
      ok ? 1500 : 2400,
    );
  }
</script>

{#snippet actionToggle()}
  <button type="button" class="icon-btn action-toggle" aria-expanded={actionsOpen}
    aria-label={role === 'user' ? 'Message actions' : 'Reply actions'}
    onclick={() => { actionsOpen = !actionsOpen; }}>
    <Icon name={actionsOpen ? 'x' : 'ellipsis'} size={17} />
  </button>
{/snippet}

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
    {#if text.trim()}
      <div class="msg-actions msg-actions-user" data-copy-state={copyState}>
        {@render actionToggle()}
        {#if copyState === 'failed'}
          <span class="copy-failed-label" role="status">Copy failed</span>
        {/if}
        <button
          type="button"
          class="icon-btn msg-copy-btn"
          data-copied={copyState === 'copied' ? 'true' : undefined}
          data-failed={copyState === 'failed' ? 'true' : undefined}
          onclick={() => void copyMessage()}
          aria-label="Copy message"
          title={copyState === 'failed' ? 'Copy failed' : 'Copy'}
        >
          <Icon
            name={copyState === 'copied'
              ? 'check'
              : copyState === 'failed'
                ? 'triangle-alert'
                : 'copy'}
            size={13}
          />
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
    {/if}
  </article>

  {#if previewImage}
    <dialog
      bind:this={lightboxEl}
      class="image-lightbox"
      closedby="any"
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
      <div class="msg-actions msg-actions-assistant" data-copy-state={copyState}>
        {@render actionToggle()}
        <button
          type="button"
          class="icon-btn msg-copy-btn"
          data-copied={copyState === 'copied' ? 'true' : undefined}
          data-failed={copyState === 'failed' ? 'true' : undefined}
          onclick={() => void copyMessage()}
          aria-label="Copy markdown response"
          title={copyState === 'failed' ? 'Copy failed' : 'Copy markdown'}
        >
          <Icon
            name={copyState === 'copied'
              ? 'check'
              : copyState === 'failed'
                ? 'triangle-alert'
                : 'copy'}
            size={13}
          />
        </button>
        {#if onFork}
          <button
            type="button"
            class="icon-btn msg-fork-btn"
            onclick={onFork}
            aria-label="Fork thread from this response"
            title="Fork thread here"
          >
            <Icon name="git-fork" size={13} />
          </button>
        {/if}
        {#if copyState === 'failed'}
          <span class="copy-failed-label" role="status">Copy failed</span>
        {/if}
        {#if formattedTime}
          <time class="msg-timestamp" datetime={formattedTime.iso}>{formattedTime.label}</time>
        {/if}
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

  @media (hover: hover) {
    .user-attach-image-btn:hover {
      border-color: var(--ring);
    }
  }

  .user-attach-image-btn:active {
    border-color: var(--ring);
    opacity: 0.9;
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

  .action-toggle { display: none; }

  .msg-timestamp {
    margin-inline-start: var(--sp-1);
    font-size: var(--text-2xs);
    color: var(--text-faint);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
    user-select: none;
  }

  .msg-row:focus-within .msg-actions,
  .msg-actions[data-copy-state='copied'],
  .msg-actions[data-copy-state='failed'] {
    opacity: 1;
  }

  .msg-copy-btn[data-copied='true'] {
    color: var(--ok-text);
  }

  .msg-copy-btn[data-failed='true'] {
    color: var(--err-text);
  }

  .copy-failed-label {
    font-size: var(--text-2xs);
    font-weight: 500;
    color: var(--err-text);
    white-space: nowrap;
    padding-inline: var(--sp-1);
  }

  @media (hover: hover) {
    .msg-row:hover .msg-actions {
      opacity: 1;
    }
  }

  @media (pointer: coarse) {
    .lightbox-header :global(.icon-btn),
    .markdown-body :global(.code-copy-btn) {
      inline-size: var(--target-size);
      block-size: var(--target-size);
      min-inline-size: var(--target-size);
      min-block-size: var(--target-size);
    }

    .markdown-body :global(.code-head) {
      min-block-size: max(2rem, var(--target-size));
      block-size: auto;
    }
  }

  @media (pointer: coarse), (hover: none) {
    .msg-row {
      gap: 2px;
    }

    .msg-actions {
      opacity: 1;
      gap: var(--sp-1);
      min-block-size: 1.75rem;
    }

    .msg-actions-user { margin-inline-end: -0.375rem; }
    .msg-actions-assistant { margin-inline-start: -0.375rem; }

    .msg-actions .icon-btn {
      inline-size: var(--target-size);
      block-size: var(--target-size);
      margin-block: -0.5rem;
    }

    .action-toggle { display: inline-grid; }
    .action-toggle[aria-expanded='false'] { color: var(--text-muted); }
    .action-toggle[aria-expanded='false'] ~ * { display: none; }
  }
</style>
