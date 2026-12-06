<script module lang="ts">
  export const VISUAL_LEAF_KINDS: ReadonlySet<string> = new Set([
    'Metric', 'SegmentedBar', 'Table', 'CodeBlock', 'Chart', 'GeoMap', 'Diagram',
    'Image', 'Video', 'AudioPlayer',
  ]);

  const loadA2UIChart = () => import('./A2UIChart.svelte');
  const loadA2UIGeoMap = () => import('./A2UIGeoMap.svelte');
  const loadA2UIDiagram = () => import('./A2UIDiagram.svelte');
</script>

<script lang="ts">
  import { resolveDynamicString, resolveDynamicValue, type A2UIComponentDef } from '../a2ui';
  import A2UICodeBlock from './A2UICodeBlock.svelte';
  import A2UILazyHost from './A2UILazyHost.svelte';
  import A2UIMedia from './A2UIMedia.svelte';
  import A2UIMetric from './A2UIMetric.svelte';
  import A2UISegmentedBar, { type SegmentItem } from './A2UISegmentedBar.svelte';
  import A2UITable, { type TableColumn } from './A2UITable.svelte';

  interface Props {
    comp: A2UIComponentDef;
    dataModel: Record<string, unknown>;
    basePath?: string;
    itemIndex?: number;
    weightStyle?: string;
    a11yLabel?: string;
    allowRemoteMedia?: boolean;
    onCopied?: (message: string) => void;
    highlight?: (el: HTMLElement, lang?: string) => Promise<void>;
  }

  let {
    comp, dataModel, basePath = '', itemIndex, weightStyle, a11yLabel,
    allowRemoteMedia = true, onCopied, highlight,
  }: Props = $props();
  const kind = $derived(comp.component);
</script>

{#if kind === 'Metric'}
  {@const rawSpark = resolveDynamicValue(comp.sparkline, dataModel, basePath, itemIndex)}
  <A2UIMetric
    label={resolveDynamicString(comp.label, dataModel, basePath, itemIndex)}
    value={resolveDynamicString(comp.value, dataModel, basePath, itemIndex)}
    delta={resolveDynamicString(comp.delta, dataModel, basePath, itemIndex)}
    caption={resolveDynamicString(comp.caption, dataModel, basePath, itemIndex)}
    tone={typeof comp.tone === 'string' ? comp.tone : 'neutral'}
    sparkline={Array.isArray(rawSpark) ? (rawSpark as number[]) : []}
    style={weightStyle}
    ariaLabel={a11yLabel}
  />

{:else if kind === 'SegmentedBar'}
  {@const rawSegs = resolveDynamicValue(comp.segments, dataModel, basePath, itemIndex)}
  <A2UISegmentedBar
    title={resolveDynamicString(comp.title, dataModel, basePath, itemIndex)}
    segments={Array.isArray(rawSegs) ? (rawSegs as SegmentItem[]) : []}
    total={typeof comp.total === 'number' ? comp.total : undefined}
    unit={typeof comp.unit === 'string' ? comp.unit : ''}
    threshold={typeof comp.threshold === 'number' ? comp.threshold : undefined}
    thresholdLabel={resolveDynamicString(comp.thresholdLabel, dataModel, basePath, itemIndex)}
    showLegend={comp.showLegend !== false}
    style={weightStyle}
    ariaLabel={a11yLabel}
  />

{:else if kind === 'Table'}
  {@const rawRows = resolveDynamicValue(comp.rows, dataModel, basePath, itemIndex)}
  <A2UITable
    title={resolveDynamicString(comp.title, dataModel, basePath, itemIndex)}
    columns={Array.isArray(comp.columns) ? (comp.columns as TableColumn[]) : []}
    rows={Array.isArray(rawRows) ? (rawRows as Record<string, unknown>[]) : []}
    sortable={comp.sortable !== false}
    defaultSort={comp.defaultSort && typeof comp.defaultSort === 'object'
      ? (comp.defaultSort as { key: string; dir?: 'asc' | 'desc' })
      : undefined}
    searchable={Boolean(comp.searchable)}
    compact={Boolean(comp.compact)}
    maxHeight={typeof comp.maxHeight === 'number' ? comp.maxHeight : undefined}
    style={weightStyle}
    ariaLabel={a11yLabel}
  />

{:else if kind === 'CodeBlock'}
  <A2UICodeBlock
    code={resolveDynamicString(comp.code, dataModel, basePath, itemIndex)}
    language={typeof comp.language === 'string' ? comp.language : ''}
    filename={resolveDynamicString(comp.filename, dataModel, basePath, itemIndex)}
    maxHeight={typeof comp.maxHeight === 'number' ? comp.maxHeight : undefined}
    {onCopied}
    {highlight}
    style={weightStyle}
  />

{:else if kind === 'Chart'}
  {@const rawData = resolveDynamicValue(comp.data, dataModel, basePath, itemIndex)}
  <A2UILazyHost
    loader={loadA2UIChart}
    label="Loading chart…"
    props={{
      chartType: typeof comp.chartType === 'string' ? comp.chartType : 'bar',
      title: resolveDynamicString(comp.title, dataModel, basePath, itemIndex),
      data: Array.isArray(rawData) ? rawData : [],
      xKey: typeof comp.xKey === 'string' ? comp.xKey : 'x',
      series: Array.isArray(comp.series) ? comp.series : [],
      height: typeof comp.height === 'number' ? comp.height : 240,
      showLegend: typeof comp.showLegend === 'boolean' ? comp.showLegend : undefined,
      showGrid: comp.showGrid !== false,
      valueFormat: typeof comp.valueFormat === 'string' ? comp.valueFormat : 'number',
      xLabel: typeof comp.xLabel === 'string' ? comp.xLabel : '',
      yLabel: typeof comp.yLabel === 'string' ? comp.yLabel : '',
      style: weightStyle,
      ariaLabel: a11yLabel,
    }}
  />

{:else if kind === 'GeoMap'}
  {@const rawData = resolveDynamicValue(comp.data, dataModel, basePath, itemIndex)}
  <A2UILazyHost
    loader={loadA2UIGeoMap}
    label="Loading map…"
    props={{
      scope: comp.scope === 'world' ? 'world' : 'us-states',
      title: resolveDynamicString(comp.title, dataModel, basePath, itemIndex),
      data: Array.isArray(rawData) ? rawData : [],
      mode: comp.mode === 'diverging' || comp.mode === 'categorical' ? comp.mode : 'sequential',
      categories: Array.isArray(comp.categories) ? comp.categories : [],
      colorRange: Array.isArray(comp.colorRange) ? comp.colorRange : undefined,
      valueLabel: typeof comp.valueLabel === 'string' ? comp.valueLabel : '',
      valueFormat: typeof comp.valueFormat === 'string' ? comp.valueFormat : 'number',
      height: typeof comp.height === 'number' ? comp.height : 300,
      showLegend: comp.showLegend !== false,
      style: weightStyle,
      ariaLabel: a11yLabel,
    }}
  />

{:else if kind === 'Diagram'}
  <A2UILazyHost
    loader={loadA2UIDiagram}
    label="Rendering diagram…"
    props={{
      source: resolveDynamicString(comp.source, dataModel, basePath, itemIndex),
      title: resolveDynamicString(comp.title, dataModel, basePath, itemIndex),
      caption: resolveDynamicString(comp.caption, dataModel, basePath, itemIndex),
      maxHeight: typeof comp.maxHeight === 'number' ? comp.maxHeight : undefined,
      style: weightStyle,
      ariaLabel: a11yLabel,
    }}
  />

{:else if kind === 'Image' || kind === 'Video' || kind === 'AudioPlayer'}
  <A2UIMedia {kind} {comp} {dataModel} {basePath} {itemIndex} {weightStyle} {a11yLabel} {allowRemoteMedia} />
{/if}
