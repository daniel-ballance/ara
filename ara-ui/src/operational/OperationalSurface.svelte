<script lang="ts">
  import Self from './OperationalSurface.svelte';
  import A2UILogStream, { type LogStreamGap, type LogStreamLine } from './A2UILogStream.svelte';
  import A2UIOperationalHost from './A2UIOperationalHost.svelte';
  import {
    MAX_SURFACE_DEPTH,
    evaluateChecks,
    isDataBinding,
    resolveA2UIChildren,
    resolveButtonAction,
    resolveDynamicString,
    resolveDynamicValue,
    setJsonPointer,
    type A2UIActionMessage,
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
  const checkResult = $derived(
    comp?.['@checks']
      ? evaluateChecks(comp['@checks'], surface.dataModel, basePath, itemIndex)
      : { valid: true, errors: [] as string[] },
  );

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

  function writeBound(bindingDef: unknown, nextVal: unknown) {
    if (!isDataBinding(bindingDef)) return;
    onDataChange(setJsonPointer(surface.dataModel, bindingDef['@path'], nextVal, basePath));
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
    <div class="op-card">
      {#if typeof comp.child === 'string'}
        <Self {surface} componentId={comp.child} {basePath} {itemIndex} depth={depth + 1} ancestors={nextAncestors} {disabled} {pageState} {onAction} {onDataChange} {onPageStatePatch} {onSelectionMirror} {onRowActivate} {onLogBackfill} {onLogRefresh} {logBuffers} />
      {/if}
    </div>

  {:else if kind === 'Column' || kind === 'Row' || kind === 'List'}
    {@const isRow = kind === 'Row'}
    {@const entries = resolveA2UIChildren(comp.children, surface.dataModel, basePath, itemIndex)}
    <div class={isRow ? 'op-row' : 'op-column'} role={kind === 'List' && entries.length ? 'list' : undefined}>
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
    <hr class="op-divider" />

  {:else if kind === 'Text'}
    {@const txt = resolveDynamicString(comp.text, surface.dataModel, basePath, itemIndex)}
    {@const variant = resolveDynamicString(comp.variant, surface.dataModel, basePath, itemIndex) || 'body'}
    <p class="op-text" class:op-caption={variant === 'caption'}>{txt}</p>

  {:else if kind === 'Metric'}
    <div class="op-metric">
      <span class="op-metric-label">{resolveDynamicString(comp.label, surface.dataModel, basePath, itemIndex)}</span>
      <strong class="op-metric-value">{resolveDynamicString(comp.value, surface.dataModel, basePath, itemIndex)}</strong>
      {#if comp.caption}
        <span class="op-caption">{resolveDynamicString(comp.caption, surface.dataModel, basePath, itemIndex)}</span>
      {/if}
    </div>

  {:else if kind === 'Table'}
    {@const rawRows = resolveDynamicValue(comp.rows, surface.dataModel, basePath, itemIndex)}
    {@const cols = Array.isArray(comp.columns) ? (comp.columns as Array<{ key: string; label: string }>) : []}
    {@const rows = Array.isArray(rawRows) ? (rawRows as Record<string, unknown>[]) : []}
    <div class="op-table-scroll" role="region" aria-label={resolveDynamicString(comp.title, surface.dataModel, basePath, itemIndex) || 'Table'}>
      <table class="op-table">
        <thead>
          <tr>
            {#each cols as col (col.key)}
              <th scope="col">{col.label}</th>
            {/each}
          </tr>
        </thead>
        <tbody>
          {#each rows as row, idx (idx)}
            <tr>
              {#each cols as col (col.key)}
                <td>{String(row?.[col.key] ?? '—')}</td>
              {/each}
            </tr>
          {:else}
            <tr><td colspan={Math.max(1, cols.length)} class="op-empty">No rows.</td></tr>
          {/each}
        </tbody>
      </table>
    </div>

  {:else if kind === 'Button'}
    {@const variant = resolveDynamicString(comp.variant, surface.dataModel, basePath, itemIndex) || 'default'}
    <button
      type="button"
      class="op-btn"
      data-variant={variant}
      disabled={disabled || !checkResult.valid}
      onclick={handleButtonClick}
    >
      {#if typeof comp.child === 'string'}
        <Self {surface} componentId={comp.child} {basePath} {itemIndex} depth={depth + 1} ancestors={nextAncestors} {disabled} {onAction} {onDataChange} />
      {:else}
        Action
      {/if}
    </button>

  {:else if kind === 'TextField'}
    {@const label = resolveDynamicString(comp.label, surface.dataModel, basePath, itemIndex)}
    {@const val = resolveDynamicString(comp.value, surface.dataModel, basePath, itemIndex)}
    <label class="op-field">
      {#if label}<span class="op-field-label">{label}</span>{/if}
      <input
        type="text"
        class="op-input"
        value={val}
        {disabled}
        oninput={(e) => writeBound(comp.value, e.currentTarget.value)}
      />
    </label>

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
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    min-inline-size: 0;
  }

  .op-row {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-2h);
    align-items: center;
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

  .op-metric {
    display: flex;
    flex-direction: column;
    gap: var(--sp-0h);
    padding: var(--sp-2h) var(--sp-3);
    border-radius: var(--r-md);
    border: 1px solid var(--border-faint);
    background: var(--surface);
    min-inline-size: 9rem;
  }

  .op-metric-label {
    font-size: var(--text-2xs);
    color: var(--text-muted);
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }

  .op-metric-value {
    font-size: var(--text-lg);
    font-weight: 600;
    color: var(--text);
    font-variant-numeric: tabular-nums;
  }

  .op-table-scroll {
    overflow: auto;
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface-raised);
  }

  .op-table {
    width: 100%;
    border-collapse: collapse;
    font-size: var(--text-xs);
  }

  .op-table th,
  .op-table td {
    padding: var(--sp-2) var(--sp-2h);
    border-block-end: 1px solid var(--border-faint);
    text-align: left;
  }

  .op-table th {
    background: var(--surface);
    color: var(--text-muted);
    font-weight: 600;
  }

  .op-empty {
    text-align: center;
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

  .op-field {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
  }

  .op-field-label {
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--text);
  }

  .op-input {
    font: inherit;
    padding: var(--sp-1h) var(--sp-2);
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    background: var(--bg);
    color: var(--text);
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
