<script lang="ts">
  import { extractUnifiedDiff } from '../lib/markdown';

  interface Props {
    name: string;
    argsRaw: string;
    argsComplete: boolean;
    result: string | null;
    status: 'running' | 'done' | 'error';
  }

  let { name, argsRaw, argsComplete, result, status }: Props = $props();

  const diffLines = $derived(extractUnifiedDiff(name, argsRaw, result));

  const argPreview = $derived.by(() => {
    const raw = argsRaw.trim();
    if (!raw) return '';
    try {
      const obj = JSON.parse(raw) as Record<string, unknown>;
      for (const key of ['path', 'file_path', 'command', 'pattern', 'query', 'url', 'code']) {
        const val = obj[key];
        if (typeof val === 'string' && val.trim()) {
          const single = val.trim().replace(/\s+/g, ' ');
          return single.length > 72 ? `${single.slice(0, 72)}…` : single;
        }
      }
      const keys = Object.keys(obj);
      return keys.length > 0 ? keys.join(', ') : '';
    } catch {
      const compact = raw.replace(/\s+/g, ' ');
      return compact.length > 72 ? `${compact.slice(0, 72)}…` : compact;
    }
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

  const statusText = $derived(
    status === 'running' ? 'Running' : status === 'error' ? 'Failed' : 'Done',
  );
  const statusTone = $derived(
    status === 'running' ? 'accent' : status === 'error' ? 'error' : 'success',
  );
</script>

<details class="tool-card" open={status === 'error' || Boolean(diffLines)}>
  <summary class="tool-summary">
    <span class="tool-icon" aria-hidden="true">
      {status === 'running' ? '⋯' : status === 'error' ? '✗' : '✓'}
    </span>
    <span class="tool-name">{name}</span>
    {#if argPreview}
      <span class="tool-preview">{argPreview}</span>
    {/if}
    <span class="chip" data-tone={statusTone}>{statusText}</span>
  </summary>

  <div class="tool-body">
    {#if formattedArgs}
      <div class="tool-section">
        <div class="section-label">
          {name === 'run_code' ? 'Python (Code Mode)' : 'Arguments'}
          {#if !argsComplete}
            <span class="streaming-hint">streaming…</span>
          {/if}
        </div>
        <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
        <pre
          class="code-scroll"
          role="region"
          aria-label="{name} arguments"
          tabindex="0"
        ><code>{formattedArgs}</code></pre>
      </div>
    {/if}

    {#if diffLines}
      <div class="tool-section">
        <div class="section-label">Diff</div>
        <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
        <pre
          class="diff-view"
          role="region"
          aria-label="{name} diff"
          tabindex="0"
        ><code>{#each diffLines as line}<span class="diff-line" data-kind={line.kind}>{line.text}</span>{/each}</code></pre>
      </div>
    {:else if result !== null}
      <div class="tool-section">
        <div class="section-label">Result</div>
        <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
        <pre
          class="code-scroll"
          role="region"
          aria-label="{name} result"
          tabindex="0"
        ><code>{result || '(empty output)'}</code></pre>
      </div>
    {/if}
  </div>
</details>

<style>
  .tool-card {
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    background: var(--surface);
    overflow: hidden;
  }

  .tool-summary {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    padding: 0.5rem 0.75rem;
    cursor: pointer;
    list-style: none;
    user-select: none;
    min-block-size: var(--target-size);
  }

  .tool-summary::-webkit-details-marker {
    display: none;
  }

  .tool-summary:hover {
    background: var(--surface-hover);
  }

  .tool-icon {
    font-family: var(--font-mono);
    font-weight: 700;
    color: var(--fg-muted);
    flex-shrink: 0;
  }

  .tool-name {
    font-family: var(--font-mono);
    font-size: 0.84rem;
    font-weight: 600;
    flex-shrink: 0;
  }

  .tool-preview {
    font-family: var(--font-mono);
    font-size: 0.8rem;
    color: var(--fg-muted);
    min-inline-size: 0;
    flex: 1;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .tool-body {
    border-block-start: 1px solid var(--border);
    padding: 0.75rem;
    display: flex;
    flex-direction: column;
    gap: 0.7rem;
  }

  .tool-section {
    display: flex;
    flex-direction: column;
    gap: 0.35rem;
  }

  .section-label {
    font-size: 0.75rem;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--fg-soft);
    display: flex;
    align-items: center;
    gap: 0.4rem;
  }

  .streaming-hint {
    color: var(--accent);
    text-transform: none;
    letter-spacing: normal;
  }
</style>
