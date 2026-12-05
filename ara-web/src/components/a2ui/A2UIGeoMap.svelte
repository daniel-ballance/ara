<script lang="ts">
  import 'layerchart/core.css';
  import { geoAlbersUsa, geoNaturalEarth1, type GeoPermissibleObjects } from 'd3-geo';
  import { scaleLinear } from 'd3-scale';
  import { Chart, Svg, Tooltip } from 'layerchart';
  import { GeoPath } from 'layerchart/geo';
  import { feature } from 'topojson-client';
  import type { GeometryCollection, Topology } from 'topojson-specification';
  import {
    formatVizValue,
    normalizeUsStateId,
    normalizeWorldCountryKey,
    resolveVizColor,
  } from './format';

  export interface GeoDatum {
    id: string;
    value?: number;
    category?: string;
    label?: string;
    detail?: string;
  }

  export interface GeoCategory {
    value: string;
    label?: string;
    color: string;
  }

  interface Props {
    scope: 'us-states' | 'world';
    title?: string;
    data: GeoDatum[];
    mode?: 'sequential' | 'diverging' | 'categorical';
    categories?: GeoCategory[];
    colorRange?: string[];
    valueLabel?: string;
    valueFormat?: string;
    height?: number;
    showLegend?: boolean;
    style?: string;
    ariaLabel?: string;
  }

  let {
    scope,
    title = '',
    data,
    mode = 'sequential',
    categories = [],
    colorRange,
    valueLabel = '',
    valueFormat = 'number',
    height = 300,
    showLegend = true,
    style,
    ariaLabel,
  }: Props = $props();

  interface GeoFeature {
    type: 'Feature';
    id?: string | number;
    properties?: { name?: string };
    geometry: unknown;
  }

  interface GeoFeatureCollection {
    type: 'FeatureCollection';
    features: GeoFeature[];
  }

  let geojson = $state<GeoFeatureCollection | null>(null);
  let loadError = $state<string | null>(null);
  let hovered = $state<{ name: string; datum?: GeoDatum } | null>(null);

  const safeHeight = $derived(Math.max(180, Math.min(640, Number.isFinite(height) ? height : 300)));

  $effect(() => {
    let active = true;
    loadError = null;
    geojson = null;
    const loader =
      scope === 'world'
        ? import('world-atlas/countries-110m.json').then((mod) => ({
            topo: (mod.default ?? mod) as unknown as Topology<{ countries: GeometryCollection }>,
            key: 'countries' as const,
          }))
        : import('us-atlas/states-10m.json').then((mod) => ({
            topo: (mod.default ?? mod) as unknown as Topology<{ states: GeometryCollection }>,
            key: 'states' as const,
          }));
    loader
      .then(({ topo, key }) => {
        if (!active) return;
        const fc = feature(topo, (topo.objects as Record<string, GeometryCollection>)[key]) as unknown as GeoFeatureCollection;
        if (scope === 'world') {
          // Omit Antarctica for cleaner regional framing.
          fc.features = fc.features.filter((f) => String(f.id ?? '') !== '010');
        }
        geojson = fc;
      })
      .catch((err) => {
        if (active) loadError = err instanceof Error ? err.message : 'Failed to load map geometry.';
      });
    return () => {
      active = false;
    };
  });

  const datumByKey = $derived.by(() => {
    const map = new Map<string, GeoDatum>();
    for (const row of Array.isArray(data) ? data : []) {
      if (!row || typeof row.id !== 'string') continue;
      const key = scope === 'us-states' ? normalizeUsStateId(row.id) : normalizeWorldCountryKey(row.id);
      if (key) map.set(key, row);
    }
    return map;
  });

  const categoryColorMap = $derived.by(() => {
    const map = new Map<string, string>();
    (Array.isArray(categories) ? categories : []).forEach((cat, idx) => {
      if (cat?.value) map.set(cat.value, resolveVizColor(cat.color, undefined, idx));
    });
    return map;
  });

  const numericExtent = $derived.by(() => {
    const vals = (Array.isArray(data) ? data : [])
      .map((d) => d?.value)
      .filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
    if (vals.length === 0) return [0, 1] as const;
    const min = Math.min(...vals);
    const max = Math.max(...vals);
    return min === max ? ([min, min + 1] as const) : ([min, max] as const);
  });

  const numericScale = $derived.by(() => {
    const [min, max] = numericExtent;
    if (mode === 'diverging') {
      const range =
        colorRange && colorRange.length >= 3
          ? [colorRange[0], colorRange[1], colorRange[2]]
          : ['#3b7ddd', '#e5e7eb', '#d64545'];
      const mid = min < 0 && max > 0 ? 0 : (min + max) / 2;
      return scaleLinear<string>().domain([min, mid, max]).range(range);
    }
    const range =
      colorRange && colorRange.length >= 2 ? [colorRange[0], colorRange[1]] : ['#dbeafe', '#1d4ed8'];
    return scaleLinear<string>().domain([min, max]).range(range);
  });

  function lookupDatum(feat: GeoFeature): GeoDatum | undefined {
    const rawId = feat.id !== undefined ? String(feat.id) : '';
    const rawName = feat.properties?.name ?? '';
    if (scope === 'us-states') {
      return (
        datumByKey.get(normalizeUsStateId(rawId)) ??
        datumByKey.get(normalizeUsStateId(rawName))
      );
    }
    return (
      datumByKey.get(normalizeWorldCountryKey(rawId)) ??
      datumByKey.get(normalizeWorldCountryKey(rawName))
    );
  }

  function fillForFeature(feat: GeoFeature): string {
    const d = lookupDatum(feat);
    if (!d) return 'var(--wash-hover)';
    if (mode === 'categorical' || (d.category && categoryColorMap.size > 0)) {
      if (d.category && categoryColorMap.has(d.category)) {
        return categoryColorMap.get(d.category)!;
      }
      if (d.category) {
        const idx = Array.from(new Set(data.map((r) => r.category).filter(Boolean))).indexOf(d.category);
        return resolveVizColor(undefined, undefined, Math.max(0, idx));
      }
    }
    if (typeof d.value === 'number' && Number.isFinite(d.value)) {
      return numericScale(d.value);
    }
    return 'var(--accent)';
  }
</script>

<div class="a2ui-geo" {style} aria-label={ariaLabel ?? (title || `${scope} map`)}>
  {#if title}
    <div class="a2ui-geo-title">{title}</div>
  {/if}

  {#if loadError}
    <div class="a2ui-geo-state" role="alert">{loadError}</div>
  {:else if !geojson}
    <div class="a2ui-geo-state" role="status">Loading map…</div>
  {:else}
    <div
      class="a2ui-geo-canvas"
      style="aspect-ratio:{scope === 'world' ? '1.85 / 1' : '1.6 / 1'};max-block-size:{safeHeight}px;"
    >
      <Chart
        geo={{
          projection: scope === 'world' ? geoNaturalEarth1 : geoAlbersUsa,
          fitGeojson: geojson as unknown as GeoPermissibleObjects,
        }}
        tooltipContext={{ mode: 'manual' }}
      >
        {#snippet children({ context })}
          <Svg>
            {#each (geojson?.features ?? []) as feat (String(feat.id ?? feat.properties?.name ?? ''))}
              {@const d = lookupDatum(feat)}
              {@const name = d?.label || feat.properties?.name || String(feat.id ?? '')}
              <GeoPath
                geojson={feat as never}
                fill={fillForFeature(feat)}
                stroke="var(--canvas)"
                strokeWidth={0.75}
                class="a2ui-geo-path"
                onpointermove={(e) => {
                  hovered = { name, datum: d };
                  context.tooltip.show(e, { name, datum: d });
                }}
                onpointerleave={() => {
                  hovered = null;
                  context.tooltip.hide();
                }}
              />
            {/each}
          </Svg>
          <Tooltip.Root>
            {#snippet children({ data: tip })}
              {@const item = tip as { name?: string; datum?: GeoDatum } | null}
              {#if item?.name}
                <div class="a2ui-geo-tip">
                  <strong>{item.name}</strong>
                  {#if item.datum?.detail}
                    <span>{item.datum.detail}</span>
                  {:else if item.datum?.value !== undefined}
                    <span>
                      {valueLabel ? `${valueLabel}: ` : ''}{formatVizValue(item.datum.value, valueFormat)}
                    </span>
                  {:else if item.datum?.category}
                    <span>{item.datum.category}</span>
                  {:else}
                    <span class="muted">No data</span>
                  {/if}
                </div>
              {/if}
            {/snippet}
          </Tooltip.Root>
        {/snippet}
      </Chart>
    </div>

    {#if hovered}
      <div class="a2ui-geo-readout">
        <strong>{hovered.name}</strong>
        {#if hovered.datum?.detail}
          <span>{hovered.datum.detail}</span>
        {:else if hovered.datum?.value !== undefined}
          <span>{valueLabel ? `${valueLabel}: ` : ''}{formatVizValue(hovered.datum.value, valueFormat)}</span>
        {/if}
      </div>
    {/if}

    {#if showLegend}
      {#if categories.length > 0}
        <div class="a2ui-geo-legend">
          {#each categories as cat (cat.value)}
            <span class="a2ui-geo-legend-item">
              <span class="a2ui-geo-swatch" style="background:{cat.color};" aria-hidden="true"></span>
              <span>{cat.label || cat.value}</span>
            </span>
          {/each}
        </div>
      {:else if mode !== 'categorical'}
        <div class="a2ui-geo-ramp">
          <span>{formatVizValue(numericExtent[0], valueFormat)}</span>
          <span
            class="a2ui-geo-ramp-bar"
            style="background:linear-gradient(90deg, {mode === 'diverging'
              ? (colorRange && colorRange.length >= 3 ? colorRange.join(', ') : '#3b7ddd, #e5e7eb, #d64545')
              : (colorRange && colorRange.length >= 2 ? colorRange.join(', ') : '#dbeafe, #1d4ed8')});"
          ></span>
          <span>{formatVizValue(numericExtent[1], valueFormat)}</span>
          {#if valueLabel}
            <span class="a2ui-geo-ramp-label">{valueLabel}</span>
          {/if}
        </div>
      {/if}
    {/if}
  {/if}
</div>

<style>
  .a2ui-geo {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
  }

  .a2ui-geo-title {
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text);
  }

  .a2ui-geo-state {
    padding: var(--sp-5);
    text-align: center;
    font-size: var(--text-xs);
    color: var(--text-muted);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface-raised);
  }

  .a2ui-geo-canvas {
    inline-size: 100%;
    min-block-size: 180px;
    padding: var(--sp-2);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface-raised);
    overflow: hidden;
  }

  .a2ui-geo-canvas :global(.a2ui-geo-path) {
    cursor: pointer;
    transition: opacity var(--dur-1);
  }

  .a2ui-geo-canvas :global(.a2ui-geo-path:hover) {
    opacity: 0.82;
  }

  .a2ui-geo-tip {
    display: flex;
    flex-direction: column;
    gap: 2px;
    font-size: var(--text-xs);
    color: var(--text);
  }

  .a2ui-geo-tip .muted {
    color: var(--text-muted);
  }

  .a2ui-geo-readout {
    display: flex;
    gap: var(--sp-2);
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .a2ui-geo-readout strong {
    color: var(--text);
  }

  .a2ui-geo-legend {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-2) var(--sp-3);
    font-size: var(--text-xs);
    color: var(--text);
  }

  .a2ui-geo-legend-item {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1h);
  }

  .a2ui-geo-swatch {
    inline-size: 0.6rem;
    block-size: 0.6rem;
    border-radius: 2px;
  }

  .a2ui-geo-ramp {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    font-size: var(--text-2xs);
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
  }

  .a2ui-geo-ramp-bar {
    inline-size: 8rem;
    block-size: 0.5rem;
    border-radius: var(--r-full);
  }

  .a2ui-geo-ramp-label {
    margin-inline-start: var(--sp-1);
  }
</style>
