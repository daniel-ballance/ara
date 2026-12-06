<script lang="ts">
  import A2UIActionForm from './A2UIActionForm.svelte';
  import A2UIDataGrid, { type DataGridColumn } from './A2UIDataGrid.svelte';
  import A2UIRecordView, { type RecordViewSection } from './A2UIRecordView.svelte';
  import {
    isDataBinding,
    resolveButtonAction,
    resolveDynamicString,
    resolveDynamicValue,
    setJsonPointer,
    type A2UIActionMessage,
    type A2UIComponentDef,
    type A2UISurfaceState,
  } from '../../lib/a2ui';

  interface Props {
    comp: A2UIComponentDef;
    surface: A2UISurfaceState;
    basePath: string;
    itemIndex?: number;
    disabled: boolean;
    a11yLabel?: string;
    weightStyle?: string;
    onAction: (msg: A2UIActionMessage) => void;
    onDataChange: (nextDataModel: Record<string, unknown>) => void;
  }

  let {
    comp,
    surface,
    basePath,
    itemIndex,
    disabled,
    a11yLabel,
    weightStyle,
    onAction,
    onDataChange,
  }: Props = $props();

  const kind = $derived(comp.component);

  function writeBound(bindingDef: unknown, nextVal: unknown) {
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
  {@const rawRows = resolveDynamicValue(comp.rows, surface.dataModel, basePath, itemIndex)}
  {@const rawSelected = resolveDynamicValue(comp.selectedIds, surface.dataModel, basePath, itemIndex)}
  {@const rawActive = resolveDynamicValue(comp.activeRowId, surface.dataModel, basePath, itemIndex)}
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
    emptyMessage={resolveDynamicString(comp.emptyMessage, surface.dataModel, basePath, itemIndex) || undefined}
    {disabled}
    style={weightStyle}
    ariaLabel={a11yLabel}
    onSelectionChange={(nextIds) => writeBound(comp.selectedIds, nextIds)}
    onActiveRowChange={(nextId) => writeBound(comp.activeRowId, nextId)}
  />
{:else if kind === 'RecordView'}
  {@const rawRecord = resolveDynamicValue(comp.record, surface.dataModel, basePath, itemIndex)}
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
