<script lang="ts">
  import A2UIVisualLeaf, { VISUAL_LEAF_KINDS } from '../visualizers/A2UIVisualLeaf.svelte';
  import A2UIFormControls from '../visualizers/A2UIFormControls.svelte';
  import A2UITabsModal from '../visualizers/A2UITabsModal.svelte';
  import { highlightCodeElement } from '../visualizers/highlight';
  import Self from './OperationalSurface.svelte';
  import A2UILogStream, { type LogStreamGap, type LogStreamLine } from './A2UILogStream.svelte';
  import A2UIOperationalHost from './A2UIOperationalHost.svelte';
  import {
    MAX_SURFACE_DEPTH,
    evaluateChecks,
    resolveA2UIChildren,
    resolveButtonAction,
    resolveDynamicString,
    resolveDynamicValue,
    type A2UIActionMessage,
    type A2UIAccessibility,
    type A2UIComponentDef,
    type A2UISurfaceState,
  } from '../a2ui';

  interface Props {
    surface: A2UISurfaceState;
    componentId?: string;
    basePath?: string;
    itemIndex?: number;
    depth?: number;
    ancestors?: ReadonlySet<string>;
    disabled?: boolean;
    pageState?: Record<string, unknown>;
    onAction: (msg: A2UIActionMessage) => void;
    onDataChange: (nextDataModel: Record<string, unknown>) => void;
    onPageStatePatch?: (patch: Record<string, unknown>) => void;
    onSelectionMirror?: (ids: Array<string | number>) => void;
    onRowActivate?: (rowId: string | number | null) => void;
    onLogBackfill?: (streamId: string, skippedFrom: number) => void;
    onLogRefresh?: (streamId: string) => void;
    logBuffers?: Record<string, { lines: LogStreamLine[]; gap: LogStreamGap | null }>;
  }

  let {
    surface,
    componentId = 'root',
    basePath = '',
    itemIndex,
    depth = 0,
    ancestors = new Set<string>(),
    disabled = false,
    pageState,
    onAction,
    onDataChange,
    onPageStatePatch,
    onSelectionMirror,
    onRowActivate,
    onLogBackfill,
    onLogRefresh,
    logBuffers,
  }: Props = $props();

  const uid = $props.id();
  let activeTab = $state(0);
  let pickerFilter = $state('');
  let touched = $state(false);

  const comp = $derived<A2UIComponentDef | undefined>(
    Object.prototype.hasOwnProperty.call(surface.components, componentId)
      ? surface.components[componentId]
      : undefined,
  );
  const isCycle = $derived(ancestors.has(componentId));
  const withinBudget = $derived(Boolean(comp && !isCycle && depth <= MAX_SURFACE_DEPTH));
  const nextAncestors = $derived.by(() => {
    const s = new Set(ancestors);
    s.add(componentId);
    return s;
  });
  const kind = $derived(comp?.component ?? '');
  const a11y = $derived(comp?.['@accessibility'] ?? comp?.accessibility as A2UIAccessibility | undefined);
  const a11yLabel = $derived(
    a11y?.label === undefined ? undefined : resolveDynamicString(a11y.label, surface.dataModel, basePath, itemIndex) || undefined,
  );
  const weightStyle = $derived(
    typeof comp?.weight === 'number' && Number.isFinite(comp.weight) ? `flex: ${comp.weight} 1 0%;` : undefined,
  );
  const checkResult = $derived(
    comp?.['@checks']
      ? evaluateChecks(comp['@checks'], surface.dataModel, basePath, itemIndex)
      : { valid: true, errors: [] as string[] },
  );

  const visibleErrors = $derived(touched ? checkResult.errors : []);

  function handleButtonClick() {
    if (!comp || !checkResult.valid) return;
    const resolved = resolveButtonAction(
      surface.surfaceId,
      comp.id,
      comp.action,
      surface.dataModel,
      basePath,
      itemIndex,
      surface.initialDataModel,
    );
    if (!resolved) return;
    if (resolved.kind === 'dataModel') {
      onDataChange(resolved.nextDataModel);
      return;
    }
    if (resolved.kind === 'event') {
      onAction(resolved.message);
    }
  }

</script>

{#if comp && withinBudget}
  {#if kind === 'DataGrid' || kind === 'RecordView' || kind === 'ActionForm'}
    <A2UIOperationalHost
      {comp}
      {surface}
      {basePath}
      {itemIndex}
      {disabled}
      {a11yLabel}
      {weightStyle}
      {pageState}
      {onAction}
      {onDataChange}
      {onPageStatePatch}
      {onSelectionMirror}
      {onRowActivate}
    />

  {:else if kind === 'LogStream'}
    {@const sid = resolveDynamicString(comp.streamId, surface.dataModel, basePath, itemIndex)}
    {@const liveBuf = sid && logBuffers ? logBuffers[sid] : undefined}
    {@const rawLines = liveBuf?.lines ?? resolveDynamicValue(comp.lines, surface.dataModel, basePath, itemIndex)}
    {@const rawGap = liveBuf?.gap ?? resolveDynamicValue(comp.gap, surface.dataModel, basePath, itemIndex)}
    <A2UILogStream
      streamId={sid || 'default'}
      title={resolveDynamicString(comp.title, surface.dataModel, basePath, itemIndex) || 'Live Log Stream'}
      lines={Array.isArray(rawLines) ? (rawLines as LogStreamLine[]) : []}
      gap={rawGap && typeof rawGap === 'object' ? (rawGap as LogStreamGap) : null}
      follow={comp.follow === undefined ? true : Boolean(resolveDynamicValue(comp.follow, surface.dataModel, basePath, itemIndex))}
      emptyMessage={resolveDynamicString(comp.emptyMessage, surface.dataModel, basePath, itemIndex) || undefined}
      onBackfill={onLogBackfill}
      onRefresh={onLogRefresh}
    />

  {:else if kind === 'Show'}
    {@const showChild = Boolean(resolveDynamicValue(comp.when, surface.dataModel, basePath, itemIndex))}
    {@const targetId = showChild ? comp.child : comp.fallback}
    {#if typeof targetId === 'string' && targetId}
      <Self {surface} componentId={targetId} {basePath} {itemIndex} depth={depth + 1} ancestors={nextAncestors} {disabled} {pageState} {onAction} {onDataChange} {onPageStatePatch} {onSelectionMirror} {onRowActivate} {onLogBackfill} {onLogRefresh} {logBuffers} />
    {/if}

  {:else if kind === 'Card'}
    <div class="op-card" style={weightStyle} aria-label={a11yLabel}>
      {#if typeof comp.child === 'string'}
        <Self {surface} componentId={comp.child} {basePath} {itemIndex} depth={depth + 1} ancestors={nextAncestors} {disabled} {pageState} {onAction} {onDataChange} {onPageStatePatch} {onSelectionMirror} {onRowActivate} {onLogBackfill} {onLogRefresh} {logBuffers} />
      {/if}
    </div>

  {:else if kind === 'Column' || kind === 'Row' || kind === 'List'}
    {@const isRow = kind === 'Row'}
    {@const entries = resolveA2UIChildren(comp.children, surface.dataModel, basePath, itemIndex)}
    {@const rowHasWideVisual = isRow && entries.some((entry) => {
      const childKind = surface.components[entry.id]?.component;
      return childKind === 'Chart' || childKind === 'SegmentedBar' || childKind === 'Table'
        || childKind === 'DataGrid' || childKind === 'GeoMap' || childKind === 'Diagram' || childKind === 'CodeBlock';
    })}
    {@const rowHasMetric = isRow && entries.some((entry) => surface.components[entry.id]?.component === 'Metric')}
    <div class={isRow ? 'op-row' : 'op-column'} role={kind === 'List' && entries.length ? 'list' : undefined}
      data-visual-row={rowHasWideVisual ? 'true' : undefined}
      data-metric-row={rowHasMetric && !rowHasWideVisual ? 'true' : undefined}
      style={weightStyle} aria-label={a11yLabel}>
      {#each entries as entry (entry.key)}
        <Self
          {surface}
          componentId={entry.id}
          basePath={entry.childBasePath}
          itemIndex={entry.childIndex}
          depth={depth + 1}
          ancestors={nextAncestors}
          {disabled}
          {pageState}
          {onAction}
          {onDataChange}
          {onPageStatePatch}
          {onSelectionMirror}
          {onRowActivate}
          {onLogBackfill}
          {onLogRefresh}
          {logBuffers}
        />
      {/each}
    </div>

  {:else if kind === 'Divider'}
    <hr class="op-divider" style={weightStyle} />

  {:else if kind === 'Text'}
    {@const txt = resolveDynamicString(comp.text, surface.dataModel, basePath, itemIndex)}
    {@const variant = resolveDynamicString(comp.variant, surface.dataModel, basePath, itemIndex) || 'body'}
    <p class="op-text" class:op-caption={variant === 'caption'} style={weightStyle} aria-label={a11yLabel}>{txt}</p>

  {:else if VISUAL_LEAF_KINDS.has(kind)}
    <A2UIVisualLeaf {comp} dataModel={surface.dataModel} {basePath} {itemIndex} {a11yLabel} {weightStyle}
      allowRemoteMedia={false} highlight={highlightCodeElement} />

  {:else if kind === 'Button'}
    {@const variant = resolveDynamicString(comp.variant, surface.dataModel, basePath, itemIndex) || 'default'}
    <button
      type="button"
      class="op-btn"
      data-variant={variant}
      style={weightStyle}
      aria-label={a11yLabel}
      disabled={disabled || !checkResult.valid}
      onclick={handleButtonClick}
    >
      {#if typeof comp.child === 'string'}
        <Self {surface} componentId={comp.child} {basePath} {itemIndex} depth={depth + 1} ancestors={nextAncestors} {disabled} {onAction} {onDataChange} />
      {:else}
        Action
      {/if}
    </button>

  {:else if kind === 'TextField' || kind === 'CheckBox' || kind === 'ChoicePicker' || kind === 'Slider' || kind === 'DateTimeInput'}
    <A2UIFormControls {comp} {surface} {uid} {basePath} {itemIndex} {disabled} {a11yLabel} {weightStyle}
      bind:pickerFilter bind:touched {visibleErrors} {onDataChange} />

  {:else if kind === 'Tabs' || kind === 'Modal'}
    {#snippet renderChild(childId: string)}
      <Self {surface} componentId={childId} {basePath} {itemIndex} depth={depth + 1}
        ancestors={nextAncestors} {disabled} {pageState} {onAction} {onDataChange} {onPageStatePatch}
        {onSelectionMirror} {onRowActivate} {onLogBackfill} {onLogRefresh} {logBuffers} />
    {/snippet}
    <A2UITabsModal {comp} {surface} {uid} {basePath} {itemIndex} {disabled} {a11yLabel} {weightStyle} bind:activeTab {renderChild} />

  {:else}
    <pre class="op-json"><code>{JSON.stringify(comp, null, 2)}</code></pre>
  {/if}
{/if}

<style>
  .op-card {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2h);
    padding: var(--sp-3h) var(--sp-4);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-lg);
    background: var(--surface-raised);
    min-inline-size: 0;
  }

  .op-column {
    container: op-tile / inline-size;
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    min-inline-size: 0;
  }

  .op-row {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-3);
    align-items: stretch;
    min-inline-size: 0;
  }

  .op-row > :global(*) {
    min-inline-size: 0;
  }

  .op-row[data-metric-row='true'] > :global(*) {
    flex: 1 1 min(100%, 11rem);
  }

  .op-row[data-visual-row='true'] > :global(*) {
    flex: 1 1 min(100%, 20rem);
  }

  @container op-tile (inline-size < 40rem) {
    .op-row[data-visual-row='true'] {
      flex-direction: column;
    }
    .op-row[data-visual-row='true'] > :global(*) {
      flex: 1 1 auto;
      inline-size: 100%;
    }
  }

  .op-divider {
    border: 0;
    border-block-start: 1px solid var(--border-faint);
    margin: var(--sp-1) 0;
  }

  .op-text {
    margin: 0;
    font-size: var(--text-sm);
    color: var(--text);
    line-height: 1.5;
  }

  .op-caption {
    font-size: var(--text-xs);
    color: var(--text-muted);
  }


  .op-btn {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1h);
    min-block-size: var(--h-control);
    padding: 0 var(--sp-3);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--surface-raised);
    color: var(--text);
    font: inherit;
    font-size: var(--text-sm);
    font-weight: 500;
    cursor: pointer;
  }

  .op-btn[data-variant='primary'] {
    background: var(--accent);
    border-color: var(--accent);
    color: var(--accent-ink);
  }

  .op-btn:disabled {
    opacity: 0.55;
    cursor: not-allowed;
  }


  .op-json {
    margin: 0;
    padding: var(--sp-2);
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    border-radius: var(--r-md);
    background: var(--code-bg);
    overflow: auto;
  }
</style>
