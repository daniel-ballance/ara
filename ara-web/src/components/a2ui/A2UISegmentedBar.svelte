<script lang="ts">
  import { formatVizValue, resolveVizColor } from './format';

  export interface SegmentItem {
    label: string;
    value: number;
    color?: string;
    tone?: string;
  }

  interface Props {
    title?: string;
    segments: SegmentItem[];
    total?: number;
    unit?: string;
    threshold?: number;
    thresholdLabel?: string;
    showLegend?: boolean;
    style?: string;
    ariaLabel?: string;
  }

  let {
    title = '',
    segments,
    total,
    unit = '',
    threshold,
    thresholdLabel = '',
    showLegend = true,
    style,
    ariaLabel,
  }: Props = $props();

  const normalized = $derived(
    segments
      .filter((s) => s && typeof s.value === 'number' && Number.isFinite(s.value) && s.value >= 0)
      .map((s, i) => ({
        label: String(s.label ?? ''),
        value: s.value,
        color: resolveVizColor(s.color, s.tone, i),
      })),
  );

  const sumValues = $derived(normalized.reduce((acc, s) => acc + s.value, 0));
  const denom = $derived(
    typeof total === 'number' && Number.isFinite(total) && total > 0
      ? Math.max(total, sumValues)
      : sumValues || 1,
  );
  const thresholdPct = $derived(
    typeof threshold === 'number' && Number.isFinite(threshold) && threshold > 0 && threshold <= denom
      ? (threshold / denom) * 100
      : null,
  );
  const suffix = $derived(unit ? ` ${unit}` : '');
</script>

<div class="a2ui-seg" {style} aria-label={ariaLabel ?? (title || 'Segmented bar')}>
  {#if title || thresholdLabel}
    <div class="a2ui-seg-head">
      {#if title}
        <span class="a2ui-seg-title">{title}</span>
      {/if}
      {#if thresholdLabel || threshold !== undefined}
        <span class="a2ui-seg-target">
          {thresholdLabel || `${formatVizValue(threshold)}${suffix}`}
        </span>
      {/if}
    </div>
  {/if}

  <div class="a2ui-seg-track-wrap">
    <div class="a2ui-seg-track" role="img" aria-label={normalized.map((s) => `${s.label}: ${s.value}${suffix}`).join(', ')}>
      {#each normalized as seg (seg.label)}
        {@const pct = (seg.value / denom) * 100}
        {#if pct > 0}
          <div
            class="a2ui-seg-slice"
            style="inline-size:{pct.toFixed(3)}%;background:{seg.color};"
            title="{seg.label}: {formatVizValue(seg.value)}{suffix} ({pct.toFixed(1)}%)"
          ></div>
        {/if}
      {/each}
    </div>
    {#if thresholdPct !== null}
      <div
        class="a2ui-seg-marker"
        style="inset-inline-start:{thresholdPct.toFixed(3)}%;"
        aria-hidden="true"
      ></div>
    {/if}
  </div>

  {#if showLegend && normalized.length > 0}
    <div class="a2ui-seg-legend">
      {#each normalized as seg (seg.label)}
        {@const pct = (seg.value / denom) * 100}
        <div class="a2ui-seg-legend-item">
          <span class="a2ui-seg-swatch" style="background:{seg.color};" aria-hidden="true"></span>
          <span class="a2ui-seg-name">{seg.label}</span>
          <span class="a2ui-seg-num">{formatVizValue(seg.value)}{suffix}</span>
          <span class="a2ui-seg-pct">({pct.toFixed(1)}%)</span>
        </div>
      {/each}
    </div>
  {/if}
</div>

<style>
  .a2ui-seg {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
  }

  .a2ui-seg-head {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: var(--sp-2);
    flex-wrap: wrap;
  }

  .a2ui-seg-title {
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text);
  }

  .a2ui-seg-target {
    font-size: var(--text-xs);
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
  }

  .a2ui-seg-track-wrap {
    position: relative;
    padding-block: 3px;
  }

  .a2ui-seg-track {
    display: flex;
    block-size: 1rem;
    border-radius: var(--r-full);
    overflow: hidden;
    background: var(--wash-hover);
    gap: 1.5px;
  }

  .a2ui-seg-slice {
    block-size: 100%;
    transition: inline-size var(--dur-2) var(--ease-out);
  }

  .a2ui-seg-marker {
    position: absolute;
    inset-block: 0;
    inline-size: 2px;
    transform: translateX(-50%);
    background: var(--ink);
    border-radius: 1px;
    pointer-events: none;
  }

  .a2ui-seg-legend {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-2) var(--sp-4);
    font-size: var(--text-xs);
  }

  .a2ui-seg-legend-item {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1h);
  }

  .a2ui-seg-swatch {
    inline-size: 0.55rem;
    block-size: 0.55rem;
    border-radius: 2px;
    flex-shrink: 0;
  }

  .a2ui-seg-name {
    color: var(--text);
    font-weight: 500;
  }

  .a2ui-seg-num {
    color: var(--text);
    font-weight: 600;
    font-variant-numeric: tabular-nums;
  }

  .a2ui-seg-pct {
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
  }
</style>
