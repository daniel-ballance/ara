<script lang="ts">
  import { onDestroy } from 'svelte';
  import { copyTextToClipboard } from '../lib/format';
  import { highlightToHtml, inferLanguageFromPath } from '../lib/highlight';
  import {
    REVEAL_STEP_EVENT,
    describeToolIntent,
    extractStructuredDiff,
    formatDuration,
  } from '../lib/timeline';
  import Icon from './Icon.svelte';

  interface Props {
    id: string;
    name: string;
    argsRaw: string;
    argsComplete: boolean;
    result: string | null;
    status: 'running' | 'done' | 'error';
    startedAtMs?: number | null;
    endedAtMs?: number | null;
    defaultOpen?: boolean;
    onCopied?: (msg: string) => void;
  }

  let {
    id,
    name,
    argsRaw,
    argsComplete,
    result,
    status,
    startedAtMs = null,
    endedAtMs = null,
    defaultOpen = false,
    onCopied,
  }: Props = $props();

  const intent = $derived(describeToolIntent(name, argsRaw));
  const diff = $derived(
    status === 'error' ? null : extractStructuredDiff(name, argsRaw, result, status),
  );
  const showOutput = $derived(
    result !== null && (!diff || result.trimStart().startsWith('Runtime error:')),
  );
  const duration = $derived(
    startedAtMs && endedAtMs && endedAtMs >= startedAtMs
      ? formatDuration(endedAtMs - startedAtMs)
      : null,
  );

  let detailsEl: HTMLDetailsElement | undefined = $state();
  let userToggled = $state<boolean | null>(null);
  let copyFeedback = $state<{ block: 'args' | 'result' | 'diff'; ok: boolean } | null>(null);
  let copyTimer: number | null = null;

  const isOpen = $derived(userToggled ?? (defaultOpen || status === 'error'));

  $effect(() => {
    const el = detailsEl;
    if (!el) return;
    const onReveal = () => {
      userToggled = true;
    };
    el.addEventListener(REVEAL_STEP_EVENT, onReveal);
    return () => el.removeEventListener(REVEAL_STEP_EVENT, onReveal);
  });

  onDestroy(() => {
    if (copyTimer !== null) window.clearTimeout(copyTimer);
  });

  const formattedArgs = $derived.by(() => {
    const raw = argsRaw.trim();
    if (!raw) return '';
    try {
      const obj = JSON.parse(raw) as Record<string, unknown>;
      if (name === 'run_code' && typeof obj.code === 'string') {
        return obj.code;
      }
      return JSON.stringify(obj, null, 2);
    } catch {
      return raw;
    }
  });

  const highlightedArgsHtml = $derived.by(() => {
    if (!formattedArgs || !argsComplete) return null;
    return highlightToHtml(formattedArgs, name === 'run_code' ? 'python' : 'json');
  });

  const diffLang = $derived(diff ? inferLanguageFromPath(diff.path) : null);

  function highlightDiffLine(kind: string, text: string): string | null {
    if (!diffLang || kind === 'header' || kind === 'hunk') return null;
    if (text.length < 2) return null;
    const prefix = text[0];
    if (prefix !== '+' && prefix !== '-' && prefix !== ' ') return null;
    const bodyHtml = highlightToHtml(text.slice(1), diffLang);
    if (!bodyHtml) return null;
    const escapedPrefix = prefix === '+' ? '+' : prefix === '-' ? '-' : ' ';
    return `${escapedPrefix}${bodyHtml}`;
  }

  function handleToggle(event: Event) {
    const el = event.currentTarget as HTMLDetailsElement;
    userToggled = el.open;
  }

  async function copyText(which: 'args' | 'result' | 'diff', text: string) {
    const ok = await copyTextToClipboard(text);
    copyFeedback = { block: which, ok };
    onCopied?.(ok ? 'Copied to clipboard' : 'Copy failed');
    if (copyTimer !== null) window.clearTimeout(copyTimer);
    copyTimer = window.setTimeout(
      () => {
        if (copyFeedback?.block === which) copyFeedback = null;
        copyTimer = null;
      },
      ok ? 1500 : 2400,
    );
  }
</script>

<details
  bind:this={detailsEl}
  class="tool-row"
  data-step-id={id}
  data-status={status}
  open={isOpen}
  ontoggle={handleToggle}
>
  <summary class="tool-summary">
    <span class="tool-glyph" data-status={status}>
      {#if status === 'running'}
        <Icon name="loader-circle" size={14} class="spin" />
      {:else if status === 'error'}
        <Icon name="circle-x" size={14} />
      {:else}
        <Icon name={intent.icon} size={14} />
      {/if}
    </span>

    <span class="tool-label" class:shimmer={status === 'running'}>
      {intent.label}
    </span>

    <span class="tool-trailing">
      {#if diff}
        <span
          class="diff-mini-stats"
          aria-label="{diff.added} {diff.added === 1 ? 'addition' : 'additions'}, {diff.removed} {diff.removed === 1 ? 'deletion' : 'deletions'}"
        >
          {#if diff.added > 0}<span class="diff-stat-add">+{diff.added}</span>{/if}
          {#if diff.removed > 0}<span class="diff-stat-del">−{diff.removed}</span>{/if}
        </span>
      {/if}
      {#if duration}
        <span class="tool-dur">{duration}</span>
      {/if}
      <span class="chev" aria-hidden="true">
        <Icon name="chevron-right" size={12} />
      </span>
    </span>
  </summary>

  <div class="tool-body">
    {#if diff}
      <div class="diff-card" data-diff-step={id}>
        <div class="diff-head">
          <Icon name="file-pen-line" size={13} />
          <span class="diff-path" title={diff.path}>{diff.path}</span>
          {#if diff.proposed}
            <span class="diff-badge">Proposed edit</span>
          {/if}
          {#if diff.added > 0}<span class="diff-stat-add">+{diff.added}</span>{/if}
          {#if diff.removed > 0}<span class="diff-stat-del">−{diff.removed}</span>{/if}
          {#if copyFeedback?.block === 'diff' && !copyFeedback.ok}
            <span class="copy-failed-label" role="status">Copy failed</span>
          {/if}
          <button
            type="button"
            class="icon-btn tool-copy-btn"
            data-copied={copyFeedback?.block === 'diff' && copyFeedback.ok ? 'true' : undefined}
            data-failed={copyFeedback?.block === 'diff' && !copyFeedback.ok ? 'true' : undefined}
            aria-label="Copy diff"
            title={copyFeedback?.block === 'diff' && !copyFeedback.ok ? 'Copy failed' : 'Copy diff'}
            onclick={() => void copyText('diff', diff.lines.map((l) => l.text).join('\n'))}
          >
            <Icon
              name={copyFeedback?.block === 'diff'
                ? copyFeedback.ok
                  ? 'check'
                  : 'triangle-alert'
                : 'copy'}
              size={13}
            />
          </button>
        </div>
        <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
        <pre class="diff-view" role="region" aria-label="Diff for {diff.path}" tabindex="0"><code class="hljs">{#each diff.lines as line}{@const hlLine = highlightDiffLine(line.kind, line.text)}<span class="diff-line" data-kind={line.kind}>{#if diff.hasLineNumbers && line.kind !== 'hunk' && line.kind !== 'header'}<span class="diff-gutter">{line.oldLine ?? ''}</span><span class="diff-gutter">{line.newLine ?? ''}</span>{/if}{#if hlLine}<span>{@html hlLine}</span>{:else}<span>{line.text}</span>{/if}</span>{/each}</code></pre>
      </div>
    {/if}

    {#if formattedArgs}
      <div class="tool-section">
        <div class="section-head">
          <span class="section-label">
            {name === 'run_code' ? 'Python (Code Mode)' : `Arguments (${name})`}
            {#if !argsComplete}
              <span class="streaming-hint">streaming…</span>
            {/if}
          </span>
          <span class="copy-control">
            {#if copyFeedback?.block === 'args' && !copyFeedback.ok}
              <span class="copy-failed-label" role="status">Copy failed</span>
            {/if}
            <button
              type="button"
              class="icon-btn tool-copy-btn"
              data-copied={copyFeedback?.block === 'args' && copyFeedback.ok ? 'true' : undefined}
              data-failed={copyFeedback?.block === 'args' && !copyFeedback.ok ? 'true' : undefined}
              aria-label="Copy arguments"
              title={copyFeedback?.block === 'args' && !copyFeedback.ok ? 'Copy failed' : 'Copy'}
              onclick={() => void copyText('args', formattedArgs)}
            >
              <Icon
                name={copyFeedback?.block === 'args'
                  ? copyFeedback.ok
                    ? 'check'
                    : 'triangle-alert'
                  : 'copy'}
                size={13}
              />
            </button>
          </span>
        </div>
        <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
        <pre
          class="code-scroll"
          role="region"
          aria-label="{name} arguments"
          tabindex="0"
        >{#if highlightedArgsHtml}<code class="hljs">{@html highlightedArgsHtml}</code>{:else}<code>{formattedArgs}</code>{/if}</pre>
      </div>
    {/if}

    {#if showOutput}
      <div class="tool-section">
        <div class="section-head">
          <span class="section-label">Output</span>
          {#if result}
            <span class="copy-control">
              {#if copyFeedback?.block === 'result' && !copyFeedback.ok}
                <span class="copy-failed-label" role="status">Copy failed</span>
              {/if}
              <button
                type="button"
                class="icon-btn tool-copy-btn"
                data-copied={copyFeedback?.block === 'result' && copyFeedback.ok ? 'true' : undefined}
                data-failed={copyFeedback?.block === 'result' && !copyFeedback.ok ? 'true' : undefined}
                aria-label="Copy output"
                title={copyFeedback?.block === 'result' && !copyFeedback.ok ? 'Copy failed' : 'Copy'}
                onclick={() => void copyText('result', result ?? '')}
              >
                <Icon
                  name={copyFeedback?.block === 'result'
                    ? copyFeedback.ok
                      ? 'check'
                      : 'triangle-alert'
                    : 'copy'}
                  size={13}
                />
              </button>
            </span>
          {/if}
        </div>
        <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
        <pre
          class="code-scroll"
          role="region"
          aria-label="{name} result"
          tabindex="0"
        ><code>{result || '(no output)'}</code></pre>
      </div>
    {:else if !diff && result === null && status === 'done'}
      <p class="missing-result">Result not included in session snapshot.</p>
    {/if}
  </div>
</details>

<style>
  .tool-row {
    border: 0;
    background: none;
    inline-size: 100%;
    min-inline-size: 0;
    scroll-margin-block-start: var(--sp-3);
  }

  .tool-summary {
    display: grid;
    grid-template-columns: var(--icon-sm) minmax(0, 1fr) auto;
    align-items: center;
    gap: var(--sp-2);
    inline-size: 100%;
    min-block-size: max(1.75rem, var(--target-size));
    padding-inline: var(--sp-2);
    margin-inline: 0;
    border-radius: var(--r-sm);
    color: var(--text-muted);
    font-size: var(--text-sm);
    cursor: pointer;
    list-style: none;
    user-select: none;
    transition:
      background-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  .tool-summary::-webkit-details-marker {
    display: none;
  }

  @media (hover: hover) {
    .tool-summary:hover {
      background: var(--wash-hover);
      color: var(--text);
    }
  }

  .tool-summary:active {
    background: var(--wash-press);
    color: var(--text);
  }

  .tool-row[data-status='error'] > .tool-summary {
    color: var(--err-text);
  }

  .tool-glyph {
    display: grid;
    place-items: center;
    color: var(--icon-muted);
  }

  .tool-glyph[data-status='running'] {
    color: var(--accent);
  }

  .tool-glyph[data-status='error'] {
    color: var(--err-text);
  }

  .tool-label {
    min-inline-size: 0;
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    font-weight: 500;
    color: inherit;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .tool-trailing {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-2);
    flex-shrink: 0;
    white-space: nowrap;
  }

  .diff-mini-stats {
    display: inline-flex;
    gap: 4px;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    font-weight: 500;
  }

  .tool-dur {
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .chev {
    display: grid;
    place-items: center;
    color: var(--icon-muted);
    opacity: 0;
    transition:
      rotate var(--dur-2) var(--ease-out),
      opacity var(--dur-1) var(--ease-out);
  }

  @media (hover: none), (pointer: coarse) {
    .chev {
      opacity: 0.7;
    }
  }

  .tool-summary:is(:hover, :focus-visible) .chev,
  .tool-row[open] > .tool-summary .chev {
    opacity: 1;
  }

  .tool-row[open] > .tool-summary .chev {
    rotate: 90deg;
  }

  .copy-control {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1);
    flex-shrink: 0;
  }

  .copy-failed-label {
    font-family: var(--font-sans);
    font-size: var(--text-2xs);
    font-weight: 500;
    color: var(--err-text);
    white-space: nowrap;
  }

  .tool-copy-btn[data-copied='true'] {
    color: var(--ok-text);
  }

  .tool-copy-btn[data-failed='true'] {
    color: var(--err-text);
  }

  @media (pointer: coarse) {
    .tool-copy-btn {
      inline-size: var(--target-size);
      block-size: var(--target-size);
      min-inline-size: var(--target-size);
      min-block-size: var(--target-size);
    }
  }

  .tool-body {
    padding: var(--sp-1) 0 var(--sp-2) calc(var(--icon-sm) + var(--sp-2));
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
    min-inline-size: 0;
    max-inline-size: 100%;
  }

  .tool-section {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
    min-inline-size: 0;
    max-inline-size: 100%;
  }

  @container work-cluster (inline-size < 34rem) {
    .tool-summary {
      padding-inline: var(--sp-1h);
      gap: var(--sp-1h);
    }

    .tool-trailing {
      gap: var(--sp-1h);
    }

    .tool-body {
      padding-inline-start: var(--sp-2);
    }
  }

  .section-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
  }

  .section-label {
    font-size: var(--text-2xs);
    font-weight: 500;
    color: var(--text-muted);
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1h);
  }

  .streaming-hint {
    color: var(--accent-text);
  }

  .missing-result {
    margin: 0;
    font-size: var(--text-xs);
    color: var(--text-faint);
    font-style: italic;
  }
</style>
