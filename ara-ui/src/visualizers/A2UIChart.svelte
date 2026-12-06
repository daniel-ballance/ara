<script lang="ts">
  import 'layerchart/core.css';
  import { AreaChart, BarChart, LineChart, PieChart, ScatterChart } from 'layerchart';
  import { formatVizValue, resolveVizColor } from './format';

  export interface ChartSeriesSpec {
    key: string;
    label?: string;
    color?: string;
    tone?: string;
  }

  interface Props {
    chartType: string;
    title?: string;
    data: Record<string, unknown>[];
    xKey: string;
    series: ChartSeriesSpec[];
    height?: number;
    showLegend?: boolean;
    showGrid?: boolean;
    valueFormat?: string;
    xLabel?: string;
    yLabel?: string;
    style?: string;
    ariaLabel?: string;
  }

  let {
    chartType,
    title = '',
    data,
    xKey,
    series,
    height = 240,
    showLegend,
    showGrid = true,
    valueFormat = 'number',
    xLabel = '',
    yLabel = '',
    style,
    ariaLabel,
  }: Props = $props();

  const safeData = $derived(Array.isArray(data) ? data.filter((d) => d && typeof d === 'object') : []);
  const safeHeight = $derived(Math.max(140, Math.min(640, Number.isFinite(height) ? height : 240)));

  const resolvedSeries = $derived(
    (Array.isArray(series) ? series : []).map((s, idx) => ({
      key: s.key,
      label: s.label || s.key,
      color: resolveVizColor(s.color, s.tone, idx),
    })),
  );

  const legendVisible = $derived(
    showLegend ?? (resolvedSeries.length > 1 || chartType === 'pie' || chartType === 'donut'),
  );

  const pieData = $derived.by(() => {
    const valKey = resolvedSeries[0]?.key ?? 'value';
    return safeData
      .map((row, idx) => ({
        key: String(row[xKey] ?? `Item ${idx + 1}`),
        label: String(row[xKey] ?? `Item ${idx + 1}`),
        value: typeof row[valKey] === 'number' && Number.isFinite(row[valKey]) ? (row[valKey] as number) : 0,
        color: resolveVizColor(row.color, row.tone, idx),
      }))
      .filter((item) => item.value > 0);
  });

  const isHorizontal = $derived(chartType === 'horizontalBar');
  const isStacked = $derived(chartType === 'stackedBar');

  const formatTick = (v: unknown) => formatVizValue(v, valueFormat);

  /** Compute safe chart padding from formatted tick widths so axis labels never clip outside the SVG. */
  const chartPadding = $derived.by(() => {
    if (isHorizontal) {
      let maxCatChars = 6;
      for (const row of safeData) {
        const len = String(row[xKey] ?? '').length;
        if (len > maxCatChars) maxCatChars = len;
      }
      return {
        top: 12,
        right: 24,
        bottom: 28,
        left: Math.max(72, Math.min(148, Math.ceil(maxCatChars * 6.8) + 18)),
      };
    }

    let minVal = 0;
    let maxVal = 0;
    for (const row of safeData) {
      let rowSum = 0;
      for (const s of resolvedSeries) {
        const raw = Number(row[s.key]);
        if (!Number.isFinite(raw)) continue;
        if (isStacked) {
          rowSum += raw;
        } else {
          if (raw < minVal) minVal = raw;
          if (raw > maxVal) maxVal = raw;
        }
      }
      if (isStacked) {
        if (rowSum < minVal) minVal = rowSum;
        if (rowSum > maxVal) maxVal = rowSum;
      }
    }
    const samples = [minVal, maxVal, (minVal + maxVal) / 2, maxVal * 1.1];
    let maxYChars = 3;
    for (const sample of samples) {
      const len = formatTick(Math.round(sample * 10) / 10).length;
      if (len > maxYChars) maxYChars = len;
    }
    return {
      top: 14,
      right: 20,
      bottom: 28,
      left: Math.max(46, Math.min(96, Math.ceil(maxYChars * 7.2) + 16)),
    };
  });
</script>

<div class="a2ui-viz-card" {style} aria-label={ariaLabel ?? (title || `${chartType} chart`)}>
  {#if title}
    <div class="a2ui-viz-title">{title}</div>
  {/if}

  {#if safeData.length === 0}
    <div class="a2ui-viz-empty">No chart data available.</div>
  {:else}
    <div class="a2ui-chart-box" style="block-size:{safeHeight}px;">
      {#if chartType === 'pie' || chartType === 'donut'}
        <PieChart
          data={pieData}
          key="key"
          label="label"
          value="value"
          c="key"
          cRange={pieData.map((d) => d.color)}
          innerRadius={chartType === 'donut' ? -44 : 0}
          padAngle={0.015}
          cornerRadius={3}
          legend={false}
          props={{
            tooltip: {
              context: { mode: 'manual' },
            },
          }}
        />
      {:else if chartType === 'line'}
        <LineChart
          data={safeData}
          x={xKey}
          series={resolvedSeries}
          padding={chartPadding}
          grid={showGrid}
          legend={false}
          props={{
            yAxis: { format: formatTick },
          }}
        />
      {:else if chartType === 'area'}
        <AreaChart
          data={safeData}
          x={xKey}
          series={resolvedSeries}
          padding={chartPadding}
          grid={showGrid}
          legend={false}
          props={{
            yAxis: { format: formatTick },
          }}
        />
      {:else if chartType === 'scatter'}
        <ScatterChart
          data={safeData}
          x={xKey}
          y={resolvedSeries[0]?.key ?? 'y'}
          series={resolvedSeries}
          padding={chartPadding}
          grid={showGrid}
          legend={false}
          props={{
            yAxis: { format: formatTick },
          }}
        />
      {:else}
        <BarChart
          data={safeData}
          x={isHorizontal ? undefined : xKey}
          y={isHorizontal ? xKey : undefined}
          orientation={isHorizontal ? 'horizontal' : 'vertical'}
          series={resolvedSeries}
          seriesLayout={isStacked ? 'stack' : resolvedSeries.length > 1 ? 'group' : 'auto'}
          padding={chartPadding}
          grid={showGrid}
          legend={false}
          bandPadding={0.3}
          props={{
            bars: { radius: 4, strokeWidth: 0 },
            ...(isHorizontal
              ? { xAxis: { format: formatTick } }
              : { yAxis: { format: formatTick } }),
          }}
        />
      {/if}
    </div>

    {#if xLabel || yLabel}
      <div class="a2ui-chart-axes-caption">
        {#if yLabel}<span>Y: {yLabel}</span>{/if}
        {#if xLabel}<span>X: {xLabel}</span>{/if}
      </div>
    {/if}

    {#if legendVisible}
      <div class="a2ui-viz-legend">
        {#if chartType === 'pie' || chartType === 'donut'}
          {#each pieData as item (item.key)}
            <span class="a2ui-viz-legend-item">
              <span class="a2ui-viz-swatch" style="background:{item.color};" aria-hidden="true"></span>
              <span class="a2ui-viz-legend-name">{item.label}</span>
              <span class="a2ui-viz-legend-val">{formatVizValue(item.value, valueFormat)}</span>
            </span>
          {/each}
        {:else}
          {#each resolvedSeries as s (s.key)}
            <span class="a2ui-viz-legend-item">
              <span class="a2ui-viz-swatch" style="background:{s.color};" aria-hidden="true"></span>
              <span class="a2ui-viz-legend-name">{s.label}</span>
            </span>
          {/each}
        {/if}
      </div>
    {/if}
  {/if}
</div>

<style>
  .a2ui-viz-card {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
  }

  .a2ui-viz-title {
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text);
  }

  .a2ui-viz-empty {
    padding: var(--sp-4);
    text-align: center;
    font-size: var(--text-xs);
    color: var(--text-muted);
    border: 1px dashed var(--border);
    border-radius: var(--r-md);
  }

  .a2ui-chart-box {
    inline-size: 100%;
    padding: var(--sp-2);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface-raised);
    --color-primary: var(--accent);
    --color-surface-100: var(--surface-overlay);
    --color-surface-200: var(--surface-raised);
    --color-surface-content: var(--text);
  }

  .a2ui-chart-box :global(.lc-root-container) {
    --color-primary: var(--accent);
    --color-surface-100: var(--surface-overlay);
    --color-surface-200: var(--surface-raised);
    --color-surface-content: var(--text);
    color: var(--text);
  }

  :global(.lc-tooltip-root) {
    --color-primary: var(--accent);
    --color-surface-100: var(--surface-overlay);
    --color-surface-200: var(--surface-raised);
    --color-surface-content: var(--text);
  }

  .a2ui-chart-axes-caption {
    display: flex;
    gap: var(--sp-3);
    font-size: var(--text-2xs);
    color: var(--text-faint);
  }

  .a2ui-viz-legend {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-1h) var(--sp-3);
    font-size: var(--text-xs);
  }

  .a2ui-viz-legend-item {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1h);
  }

  .a2ui-viz-swatch {
    inline-size: 0.55rem;
    block-size: 0.55rem;
    border-radius: 2px;
    flex-shrink: 0;
  }

  .a2ui-viz-legend-name {
    color: var(--text);
  }

  .a2ui-viz-legend-val {
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
  }
</style>
