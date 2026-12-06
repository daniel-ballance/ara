<script lang="ts">
  import DOMPurify from 'dompurify';
  import mermaid from 'mermaid';

  interface Props {
    source: string;
    title?: string;
    caption?: string;
    maxHeight?: number;
    style?: string;
    ariaLabel?: string;
  }

  let { source, title = '', caption = '', maxHeight, style, ariaLabel }: Props = $props();
  const rawUid = $props.id();
  const uid = rawUid.replace(/[^a-zA-Z0-9_-]/g, '');

  let svgHtml = $state('');
  let renderError = $state('');

  function isDarkMode(): boolean {
    if (typeof document === 'undefined') return true;
    const explicit = document.documentElement.getAttribute('data-theme');
    if (explicit === 'dark') return true;
    if (explicit === 'light') return false;
    return window.matchMedia?.('(prefers-color-scheme: dark)').matches ?? true;
  }

  $effect(() => {
    const code = (source || '').trim();
    if (!code) {
      svgHtml = '';
      renderError = '';
      return;
    }
    let cancelled = false;
    renderError = '';
    const dark = isDarkMode();
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: 'strict',
      theme: dark ? 'dark' : 'neutral',
      fontFamily: 'var(--font-sans)',
      htmlLabels: false,
      flowchart: { htmlLabels: false },
      themeVariables: {
        edgeLabelBackground: dark ? '#1f2026' : '#ffffff',
      },
    });
    const renderId = `ara-mmd-${uid}-${Math.random().toString(36).slice(2, 7)}`;
    mermaid
      .render(renderId, code)
      .then(({ svg }) => {
        if (cancelled) return;
        svgHtml = DOMPurify.sanitize(svg, {
          USE_PROFILES: { svg: true, svgFilters: true },
          ADD_TAGS: ['foreignObject'],
        });
      })
      .catch((err) => {
        if (cancelled) return;
        svgHtml = '';
        renderError = err instanceof Error ? err.message : 'Unable to render Mermaid diagram.';
      });
    return () => {
      cancelled = true;
    };
  });
</script>

<div class="a2ui-diagram" {style} aria-label={ariaLabel ?? (title || 'Diagram')}>
  {#if title}
    <div class="a2ui-diagram-title">{title}</div>
  {/if}

  {#if svgHtml}
    <div
      class="a2ui-diagram-canvas"
      style={maxHeight ? `max-block-size:${maxHeight}px;` : undefined}
    >
      {@html svgHtml}
    </div>
  {:else if renderError}
    <div class="a2ui-diagram-fallback" role="alert">
      <div class="a2ui-diagram-err">Diagram syntax error: {renderError}</div>
      <pre class="a2ui-diagram-src"><code>{source}</code></pre>
    </div>
  {:else}
    <div class="a2ui-diagram-loading" role="status">Rendering diagram…</div>
  {/if}

  {#if caption}
    <div class="a2ui-diagram-caption">{caption}</div>
  {/if}
</div>

<style>
  .a2ui-diagram {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
  }

  .a2ui-diagram-title {
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text);
  }

  .a2ui-diagram-canvas {
    overflow: auto;
    padding: var(--sp-3);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface-raised);
    display: flex;
    justify-content: center;
  }

  .a2ui-diagram-canvas :global(svg) {
    max-inline-size: 100%;
    block-size: auto;
  }

  .a2ui-diagram-canvas :global(.edgeLabel) {
    background-color: var(--surface-raised);
  }

  .a2ui-diagram-canvas :global(.edgeLabel .labelBkg),
  .a2ui-diagram-canvas :global(.edgeLabel p),
  .a2ui-diagram-canvas :global(.edgeLabel span) {
    background-color: var(--surface-raised) !important;
    padding-inline: 4px;
    border-radius: 3px;
  }

  .a2ui-diagram-canvas :global(.edgeLabel rect) {
    fill: var(--surface-raised) !important;
    opacity: 1 !important;
  }

  .a2ui-diagram-loading {
    padding: var(--sp-4);
    text-align: center;
    font-size: var(--text-xs);
    color: var(--text-muted);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface-raised);
  }

  .a2ui-diagram-fallback {
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    overflow: hidden;
    background: var(--code-bg);
  }

  .a2ui-diagram-err {
    padding: var(--sp-1h) var(--sp-2h);
    font-size: var(--text-xs);
    color: var(--err-text);
    background: var(--error-surface);
  }

  .a2ui-diagram-src {
    margin: 0;
    padding: var(--sp-2h);
    font-size: var(--text-xs);
    overflow: auto;
  }

  .a2ui-diagram-caption {
    font-size: var(--text-xs);
    color: var(--text-muted);
  }
</style>
