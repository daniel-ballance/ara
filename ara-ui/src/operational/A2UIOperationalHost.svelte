<script lang="ts">
  import A2UIActionForm from './A2UIActionForm.svelte';
  import A2UIDataGrid, { type DataGridColumn } from './A2UIDataGrid.svelte';
  import A2UIRecordView, { type RecordViewSection } from './A2UIRecordView.svelte';
  import {
    isDataBinding,
    resolveButtonAction,
    resolveDynamicString,
    resolveDynamicValue,
    resolveJsonPointer,
    setJsonPointer,
    type A2UIActionMessage,
    type A2UIComponentDef,
    type A2UISurfaceState,
  } from '../a2ui';

  interface Props {
    comp: A2UIComponentDef;
    surface: A2UISurfaceState;
    basePath: string;
    itemIndex?: number;
    disabled: boolean;
    a11yLabel?: string;
    weightStyle?: string;
    pageState?: Record<string, unknown>;
    onAction: (msg: A2UIActionMessage) => void;
    onDataChange: (nextDataModel: Record<string, unknown>) => void;
    onPageStatePatch?: (patch: Record<string, unknown>) => void;
    onSelectionMirror?: (ids: Array<string | number>) => void;
    onRowActivate?: (rowId: string | number | null) => void;
  }

  let {
    comp,
    surface,
    basePath,
    itemIndex,
    disabled,
    a11yLabel,
    weightStyle,
    pageState,
    onAction,
    onDataChange,
    onPageStatePatch,
    onSelectionMirror,
    onRowActivate,
  }: Props = $props();

  const kind = $derived(comp.component);

  function pagePointerOf(bindingDef: unknown): string | null {
    if (!isDataBinding(bindingDef)) return null;
    const raw = bindingDef['@path'];
    if (typeof raw !== 'string' || !raw.startsWith('@page/')) return null;
    return `/${raw.slice(6)}`;
  }

  function readBinding(bindingDef: unknown): unknown {
    const pagePtr = pagePointerOf(bindingDef);
    if (pagePtr !== null) {
      return resolveJsonPointer(pageState ?? {}, pagePtr, '');
    }
    return resolveDynamicValue(bindingDef, surface.dataModel, basePath, itemIndex);
  }

  function writeBound(bindingDef: unknown, nextVal: unknown) {
    const pagePtr = pagePointerOf(bindingDef);
    if (pagePtr !== null) {
      onPageStatePatch?.({ [pagePtr]: nextVal });
      return;
    }
    if (!isDataBinding(bindingDef)) return;
    onDataChange(setJsonPointer(surface.dataModel, bindingDef['@path'], nextVal, basePath));
  }

  function handleActionFormSubmit(nextValues: Record<string, unknown>) {
    let model = surface.dataModel;
    if (isDataBinding(comp.values)) {
      model = setJsonPointer(model, comp.values['@path'], nextValues, basePath);
      onDataChange(model);
    }
    if (!comp.action) return;
    const resolved = resolveButtonAction(
      surface.surfaceId,
      comp.id,
      comp.action,
      model,
      basePath,
      itemIndex,
      surface.initialDataModel,
    );
    if (!resolved) return;
    if (resolved.kind === 'openUrl') {
      window.open(resolved.url, '_blank', 'noopener,noreferrer');
    } else if (resolved.kind === 'dataModel') {
      onDataChange(resolved.nextDataModel);
    } else {
      onAction(resolved.message);
    }
  }
</script>

{#if kind === 'DataGrid'}
  {@const rawRows = readBinding(comp.rows)}
  {@const rawSelected = readBinding(comp.selectedIds)}
  {@const rawActive = readBinding(comp.activeRowId)}
  <A2UIDataGrid
    title={resolveDynamicString(comp.title, surface.dataModel, basePath, itemIndex)}
    rowKey={typeof comp.rowKey === 'string' ? comp.rowKey : 'id'}
    columns={Array.isArray(comp.columns) ? (comp.columns as DataGridColumn[]) : []}
    rows={Array.isArray(rawRows) ? (rawRows as Record<string, unknown>[]) : []}
    selectionMode={comp.selectionMode === 'single' || comp.selectionMode === 'multi' ? comp.selectionMode : 'none'}
    selectedIds={Array.isArray(rawSelected) ? (rawSelected as Array<string | number>) : []}
    activeRowId={typeof rawActive === 'string' || typeof rawActive === 'number' ? rawActive : null}
    sortBy={typeof comp.sortBy === 'string' ? comp.sortBy : undefined}
    sortDir={comp.sortDir === 'desc' ? 'desc' : comp.sortDir === 'asc' ? 'asc' : undefined}
    searchable={comp.searchable !== false}
    exportable={comp.exportable !== false}
    pageSize={typeof comp.pageSize === 'number' && comp.pageSize >= 5 ? Math.floor(comp.pageSize) : 50}
    emptyMessage={resolveDynamicString(comp.emptyMessage, surface.dataModel, basePath, itemIndex) || undefined}
    {disabled}
    style={weightStyle}
    ariaLabel={a11yLabel}
    onSelectionChange={(nextIds) => {
      writeBound(comp.selectedIds, nextIds);
      if (pagePointerOf(comp.selectedIds) === null) onSelectionMirror?.(nextIds);
    }}
    onActiveRowChange={(nextId) => {
      writeBound(comp.activeRowId, nextId);
      onRowActivate?.(nextId);
    }}
  />
{:else if kind === 'RecordView'}
  {@const rawRecord = readBinding(comp.record)}
  <A2UIRecordView
    title={resolveDynamicString(comp.title, surface.dataModel, basePath, itemIndex)}
    subtitle={resolveDynamicString(comp.subtitle, surface.dataModel, basePath, itemIndex)}
    status={resolveDynamicString(comp.status, surface.dataModel, basePath, itemIndex)}
    record={rawRecord && typeof rawRecord === 'object' && !Array.isArray(rawRecord)
      ? (rawRecord as Record<string, unknown>)
      : null}
    sections={Array.isArray(comp.sections) ? (comp.sections as RecordViewSection[]) : []}
    loading={Boolean(resolveDynamicValue(comp.loading, surface.dataModel, basePath, itemIndex))}
    emptyMessage={resolveDynamicString(comp.emptyMessage, surface.dataModel, basePath, itemIndex) || undefined}
    style={weightStyle}
    ariaLabel={a11yLabel}
  />
{:else if kind === 'ActionForm'}
  {@const rawSchema = resolveDynamicValue(comp.inputSchema, surface.dataModel, basePath, itemIndex)}
  {@const rawValues = resolveDynamicValue(comp.values, surface.dataModel, basePath, itemIndex)}
  {@const formDisabled = disabled || Boolean(resolveDynamicValue(comp.disabled, surface.dataModel, basePath, itemIndex))}
  <A2UIActionForm
    title={resolveDynamicString(comp.title, surface.dataModel, basePath, itemIndex)}
    description={resolveDynamicString(comp.description, surface.dataModel, basePath, itemIndex)}
    revision={typeof comp.revision === 'number' ? comp.revision : undefined}
    inputSchema={rawSchema && typeof rawSchema === 'object' && !Array.isArray(rawSchema)
      ? (rawSchema as Record<string, unknown>)
      : {}}
    values={rawValues && typeof rawValues === 'object' && !Array.isArray(rawValues)
      ? (rawValues as Record<string, unknown>)
      : {}}
    submitLabel={resolveDynamicString(comp.submitLabel, surface.dataModel, basePath, itemIndex) || 'Submit'}
    hasAction={Boolean(comp.action)}
    disabled={formDisabled}
    style={weightStyle}
    ariaLabel={a11yLabel}
    onValuesChange={(nextVals) => writeBound(comp.values, nextVals)}
    onSubmit={handleActionFormSubmit}
  />
{/if}
