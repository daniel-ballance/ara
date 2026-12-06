<script lang="ts">
  interface Props {
    label: string;
    value: string;
    delta?: string;
    caption?: string;
    tone?: string;
    sparkline?: number[];
    style?: string;
    ariaLabel?: string;
  }

  let {
    label,
    value,
    delta = '',
    caption = '',
    tone = 'neutral',
    sparkline = [],
    style,
    ariaLabel,
  }: Props = $props();

  const sparkPath = $derived.by(() => {
    const pts = sparkline.filter((n) => typeof n === 'number' && Number.isFinite(n));
    if (pts.length < 2) return '';
    const min = Math.min(...pts);
    const max = Math.max(...pts);
    const span = max - min || 1;
    const w = 100;
    const h = 24;
    const pad = 2;
    return pts
      .map((n, i) => {
        const x = (i / (pts.length - 1)) * w;
        const y = h - pad - ((n - min) / span) * (h - pad * 2);
        return `${i === 0 ? 'M' : 'L'}${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(' ');
  });
</script>

<div
  class="a2ui-metric"
  data-tone={tone}
  {style}
  aria-label={ariaLabel ?? `${label}: ${value}${delta ? `, ${delta}` : ''}`}
>
  <span class="a2ui-metric-label">{label}</span>
  <div class="a2ui-metric-value-row">
    <span class="a2ui-metric-value">{value}</span>
    {#if delta}
      <span class="a2ui-metric-delta" data-tone={tone}>{delta}</span>
    {/if}
  </div>
  {#if sparkPath}
    <svg class="a2ui-metric-spark" viewBox="0 0 100 24" preserveAspectRatio="none" aria-hidden="true">
      <path d={sparkPath} fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" />
    </svg>
  {/if}
  {#if caption}
    <span class="a2ui-metric-caption">{caption}</span>
  {/if}
</div>

<style>
  .a2ui-metric {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
    padding: var(--sp-3);
    border-radius: var(--r-md);
    border: 1px solid var(--border-faint);
    background: var(--surface-raised);
    min-inline-size: 0;
    flex: 1 1 9.5rem;
  }

  .a2ui-metric-label {
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--text-muted);
    line-height: 1.3;
  }

  .a2ui-metric-value-row {
    display: flex;
    align-items: baseline;
    flex-wrap: wrap;
    gap: var(--sp-2);
  }

  .a2ui-metric-value {
    font-size: var(--text-xl);
    font-weight: 600;
    letter-spacing: var(--tracking-tight);
    font-variant-numeric: tabular-nums;
    color: var(--text);
    line-height: 1.15;
  }

  .a2ui-metric-delta {
    font-size: var(--text-xs);
    font-weight: 500;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
    max-inline-size: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
    padding: 0.1rem 0.45rem;
    border-radius: var(--r-full);
    background: var(--wash-hover);
    color: var(--text-muted);
  }

  .a2ui-metric-delta[data-tone='positive'] {
    background: var(--ok-surface);
    color: var(--ok-text);
  }

  .a2ui-metric-delta[data-tone='negative'] {
    background: var(--error-surface);
    color: var(--err-text);
  }

  .a2ui-metric-delta[data-tone='warning'] {
    background: var(--warning-surface);
    color: var(--warn-text);
  }

  .a2ui-metric-delta[data-tone='accent'] {
    background: var(--accent-surface);
    color: var(--accent-text);
  }

  .a2ui-metric-spark {
    inline-size: 100%;
    block-size: 1.5rem;
    margin-block-start: var(--sp-0h);
    color: var(--accent);
  }

  .a2ui-metric[data-tone='positive'] .a2ui-metric-spark {
    color: var(--ok);
  }

  .a2ui-metric[data-tone='negative'] .a2ui-metric-spark {
    color: var(--err);
  }

  .a2ui-metric[data-tone='warning'] .a2ui-metric-spark {
    color: var(--warn);
  }

  .a2ui-metric-caption {
    font-size: var(--text-2xs);
    color: var(--text-faint);
    line-height: 1.3;
  }
</style>
