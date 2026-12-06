<script lang="ts">
  import { onDestroy } from 'svelte';
  import { copyTextToClipboard } from '../../lib/format';
  import { highlightCodeElement } from '../../lib/highlight';
  import Icon from '../Icon.svelte';

  interface Props {
    code: string;
    language?: string;
    filename?: string;
    maxHeight?: number;
    onCopied?: (msg: string) => void;
    style?: string;
  }

  let { code, language = '', filename = '', maxHeight, onCopied, style }: Props = $props();
  let codeEl: HTMLElement | undefined = $state();
  let copied = $state(false);
  let copyTimer: number | undefined;
  let copyRequest = 0;

  onDestroy(() => {
    copyRequest++;
    if (copyTimer !== undefined) window.clearTimeout(copyTimer);
  });

  const safeLang = $derived((language || '').replace(/[^a-z0-9_+-]/gi, ''));

  $effect(() => {
    void code;
    void safeLang;
    if (codeEl && safeLang) {
      void highlightCodeElement(codeEl, safeLang);
    }
  });

  async function handleCopy() {
    const request = ++copyRequest;
    if (await copyTextToClipboard(code) && request === copyRequest) {
      if (copyTimer !== undefined) window.clearTimeout(copyTimer);
      copied = true;
      onCopied?.('Copied code');
      copyTimer = window.setTimeout(() => {
        copyTimer = undefined;
        copied = false;
      }, 1500);
    }
  }
</script>

<div class="a2ui-codeblock" {style}>
  <div class="a2ui-codeblock-head">
    <span class="a2ui-codeblock-meta">
      {#if filename}
        <span class="a2ui-codeblock-file">{filename}</span>
      {/if}
      {#if safeLang}
        <span class="a2ui-codeblock-lang">{safeLang}</span>
      {/if}
    </span>
    <button type="button" class="a2ui-codeblock-copy" onclick={handleCopy} aria-label="Copy code">
      <Icon name={copied ? 'check' : 'copy'} size={13} />
      <span>{copied ? 'Copied' : 'Copy'}</span>
    </button>
  </div>
  <pre
    class="a2ui-codeblock-pre"
    style={maxHeight ? `max-block-size:${maxHeight}px;` : undefined}
  ><code bind:this={codeEl} class={safeLang ? `language-${safeLang}` : undefined}>{code}</code></pre>
</div>

<style>
  .a2ui-codeblock {
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    overflow: hidden;
    background: var(--code-bg);
  }

  .a2ui-codeblock-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    padding: var(--sp-1h) var(--sp-2h);
    border-block-end: 1px solid var(--border-faint);
    background: var(--surface);
    font-size: var(--text-xs);
  }

  .a2ui-codeblock-meta {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-2);
    min-inline-size: 0;
  }

  .a2ui-codeblock-file {
    font-family: var(--font-mono);
    color: var(--text);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .a2ui-codeblock-lang {
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text-muted);
    text-transform: uppercase;
  }

  .a2ui-codeblock-copy {
    display: inline-flex;
    align-items: center;
    gap: 0.25rem;
    border: none;
    background: transparent;
    color: var(--text-muted);
    font: inherit;
    cursor: pointer;
    padding: 0.15rem 0.35rem;
    border-radius: var(--r-sm);
  }

  .a2ui-codeblock-copy:hover {
    color: var(--text);
    background: var(--wash-hover);
  }

  .a2ui-codeblock-pre {
    margin: 0;
    padding: var(--sp-3);
    overflow: auto;
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    line-height: var(--leading-code);
  }
</style>
