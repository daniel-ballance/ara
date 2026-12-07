<script lang="ts">
  import {
    badgeToneForValue,
    formatOperationalValue,
    normalizeRowId,
    readFieldValue,
    rowIdKey,
    rowMatchesFilter,
    safeCsvFilename,
    serializeRowsToCsv,
    type OperationalFieldFormat,
  } from './operationalFormat';

  export interface DataGridColumn {
    key: string;
    label: string;
    align?: 'left' | 'right' | 'center';
    format?: OperationalFieldFormat;
    sortable?: boolean;
  }

  interface Props {
    title?: string;
    rowKey: string;
    columns: DataGridColumn[];
    rows: Record<string, unknown>[];
    selectionMode?: 'none' | 'single' | 'multi';
    selectedIds?: Array<string | number>;
    activeRowId?: string | number | null;
    sortBy?: string;
    sortDir?: 'asc' | 'desc';
    searchable?: boolean;
    exportable?: boolean;
    pageSize?: number;
    emptyMessage?: string;
    disabled?: boolean;
    style?: string;
    ariaLabel?: string;
    onSelectionChange?: (nextIds: Array<string | number>) => void;
    onActiveRowChange?: (nextId: string | number | null) => void;
  }

  let {
    title = '',
    rowKey,
    columns,
    rows,
    selectionMode = 'none',
    selectedIds = [],
    activeRowId = null,
    sortBy,
    sortDir,
    searchable = true,
    exportable = true,
    pageSize = 50,
    emptyMessage = 'No records found.',
    disabled = false,
    style,
    ariaLabel,
    onSelectionChange,
    onActiveRowChange,
  }: Props = $props();

  const uid = $props.id();
  const captionId = $derived(`${uid}-caption`);
  const filterId = $derived(`${uid}-filter`);
  const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });

  let userSort = $state<{ key: string; dir: 'asc' | 'desc' } | null>(null);
  let filterQuery = $state('');
  let pageIndex = $state(0);
  const sortKey = $derived(userSort?.key ?? sortBy ?? null);
  const sortDirection = $derived<'asc' | 'desc'>(
    userSort?.dir ?? (sortDir === 'desc' ? 'desc' : 'asc'),
  );
  let statusMessage = $state('');
  let selectAllEl: HTMLInputElement | undefined = $state();
  let tbodyEl: HTMLTableSectionElement | undefined = $state();

  const indexedRows = $derived.by(() => {
    const out: Array<{ row: Record<string, unknown>; id: string | number; idKey: string }> = [];
    const seen = new Set<string>();
    const source = Array.isArray(rows) ? rows : [];
    for (const row of source) {
      if (!row || typeof row !== 'object') continue;
      const id = normalizeRowId(row, rowKey);
      if (id === null) continue;
      const key = rowIdKey(id);
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({ row, id, idKey: key });
    }
    if (!sortKey) return out;
    const col = columns.find((c) => c.key === sortKey);
    const dir = sortDirection === 'asc' ? 1 : -1;
    const targetKey = sortKey;
    return [...out].sort((a, b) => {
      const av = readFieldValue(a.row, targetKey);
      const bv = readFieldValue(b.row, targetKey);
      if (col?.format === 'number' || col?.format === 'percent' || (typeof av === 'number' && typeof bv === 'number')) {
        const na = typeof av === 'number' ? av : Number(av);
        const nb = typeof bv === 'number' ? bv : Number(bv);
        if (Number.isFinite(na) && Number.isFinite(nb)) return (na - nb) * dir;
      }
      if (col?.format === 'date') {
        const da = Date.parse(String(av ?? ''));
        const db = Date.parse(String(bv ?? ''));
        if (Number.isFinite(da) && Number.isFinite(db)) return (da - db) * dir;
      }
      return collator.compare(
        formatOperationalValue(av, col?.format),
        formatOperationalValue(bv, col?.format),
      ) * dir;
    });
  });

  const filteredRows = $derived.by(() => {
    const q = filterQuery.trim();
    if (!q) return indexedRows;
    return indexedRows.filter((entry) => rowMatchesFilter(entry.row, entry.id, columns, q));
  });

  const effectivePageSize = $derived(Math.max(5, Math.floor(pageSize || 50)));
  const totalPages = $derived(Math.max(1, Math.ceil(filteredRows.length / effectivePageSize)));
  const clampedPage = $derived(Math.min(pageIndex, totalPages - 1));
  const pagedRows = $derived(
    filteredRows.slice(clampedPage * effectivePageSize, (clampedPage + 1) * effectivePageSize),
  );

  const selectedKeySet = $derived(new Set((Array.isArray(selectedIds) ? selectedIds : []).map((id) => rowIdKey(id))));
  const activeKey = $derived(activeRowId === null || activeRowId === undefined ? '' : rowIdKey(activeRowId));

  const visibleSelectedCount = $derived(
    filteredRows.reduce((count, entry) => count + (selectedKeySet.has(entry.idKey) ? 1 : 0), 0),
  );
  const allVisibleSelected = $derived(filteredRows.length > 0 && visibleSelectedCount === filteredRows.length);
  const someVisibleSelected = $derived(visibleSelectedCount > 0 && visibleSelectedCount < filteredRows.length);

  $effect(() => {
    if (selectAllEl) {
      selectAllEl.indeterminate = someVisibleSelected;
    }
  });

  $effect(() => {
    if (pageIndex !== clampedPage) pageIndex = clampedPage;
  });

  function toggleSort(col: DataGridColumn) {
    if (col.sortable === false) return;
    const nextDir: 'asc' | 'desc' = sortKey === col.key && sortDirection === 'asc' ? 'desc' : 'asc';
    userSort = { key: col.key, dir: nextDir };
    pageIndex = 0;
    statusMessage = `Sorted by ${col.label}, ${nextDir === 'asc' ? 'ascending' : 'descending'}, ${filteredRows.length} rows.`;
  }

  function exportCsv() {
    if (!filteredRows.length) return;
    const csv = serializeRowsToCsv(columns, filteredRows.map((entry) => entry.row));
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = safeCsvFilename(title || ariaLabel || rowKey);
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    statusMessage = `Exported ${filteredRows.length} rows to CSV.`;
  }

  function toggleRowSelection(id: string | number) {
    if (disabled || selectionMode === 'none' || !onSelectionChange) return;
    const key = rowIdKey(id);
    if (selectionMode === 'single') {
      const next = selectedKeySet.has(key) ? [] : [id];
      onSelectionChange(next);
      statusMessage = next.length ? `Selected ${String(id)}.` : 'Selection cleared.';
      return;
    }
    const existing = Array.isArray(selectedIds) ? selectedIds : [];
    const next = selectedKeySet.has(key)
      ? existing.filter((item) => rowIdKey(item) !== key)
      : [...existing, id];
    onSelectionChange(next);
    statusMessage = `${next.length} ${next.length === 1 ? 'row' : 'rows'} selected.`;
  }

  function toggleSelectAll() {
    if (disabled || selectionMode !== 'multi' || !onSelectionChange) return;
    const visibleKeys = new Set(filteredRows.map((entry) => entry.idKey));
    const existing = Array.isArray(selectedIds) ? selectedIds : [];
    const preserved = existing.filter((item) => !visibleKeys.has(rowIdKey(item)));
    const next = allVisibleSelected ? preserved : [...preserved, ...filteredRows.map((entry) => entry.id)];
    onSelectionChange(next);
    statusMessage = allVisibleSelected ? 'Cleared visible selection.' : `Selected all ${filteredRows.length} rows.`;
  }

  function activateRow(id: string | number) {
    if (disabled || !onActiveRowChange) return;
    onActiveRowChange(id);
  }

  function handleRowKeydown(e: KeyboardEvent, idx: number, id: string | number) {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Home' || e.key === 'End') {
      const target = e.target as HTMLElement | null;
      if (target && (target.tagName === 'INPUT' || target.tagName === 'BUTTON')) {
        if (e.key === 'Home' || e.key === 'End') return;
      }
      e.preventDefault();
      const rowsEls = tbodyEl?.querySelectorAll<HTMLTableRowElement>('tr[data-row-id]');
      if (!rowsEls || rowsEls.length === 0) return;
      const nextIdx =
        e.key === 'ArrowDown'
          ? Math.min(rowsEls.length - 1, idx + 1)
          : e.key === 'ArrowUp'
            ? Math.max(0, idx - 1)
            : e.key === 'Home'
              ? 0
              : rowsEls.length - 1;
      rowsEls[nextIdx]?.focus();
      return;
    }
    if (e.key === 'Enter') {
      e.preventDefault();
      activateRow(id);
    } else if (e.key === ' ' && selectionMode !== 'none') {
      const target = e.target as HTMLElement | null;
      if (target?.tagName === 'INPUT') return;
      e.preventDefault();
      toggleRowSelection(id);
    }
  }

  function colAlign(col: DataGridColumn): 'left' | 'right' | 'center' {
    if (col.align) return col.align;
    return col.format === 'number' || col.format === 'percent' ? 'right' : 'left';
  }
</script>

<div class="a2ui-dg-wrap" {style}>
  {#if title || (searchable && indexedRows.length > 0) || (exportable && indexedRows.length > 0) || selectionMode !== 'none'}
    <div class="a2ui-dg-toolbar">
      <div class="a2ui-dg-toolbar-left">
        {#if title}<span class="a2ui-dg-title">{title}</span>{/if}
        {#if filterQuery.trim()}
          <span class="a2ui-dg-count" data-testid="dg-filter-count">{filteredRows.length} of {indexedRows.length}</span>
        {/if}
        {#if selectionMode !== 'none'}
          <span class="a2ui-dg-count" data-has-selection={selectedIds.length > 0 ? 'true' : undefined}>
            {selectedIds.length} selected
          </span>
        {/if}
      </div>
      <div class="a2ui-dg-toolbar-right">
        {#if searchable && indexedRows.length > 0}
          <label class="sr-only" for={filterId}>Filter {title || 'rows'}</label>
          <input id={filterId} type="search" class="a2ui-dg-filter" data-testid="dg-filter-input"
            placeholder="Filter…" bind:value={filterQuery} oninput={() => { pageIndex = 0; }} />
        {/if}
        {#if exportable && filteredRows.length > 0}
          <button type="button" class="a2ui-dg-tool-btn" data-testid="dg-export-csv" onclick={exportCsv}>
            Export CSV
          </button>
        {/if}
      </div>
    </div>
  {/if}

  <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
  <div class="a2ui-dg-scroll" tabindex="0" role="region" aria-labelledby={captionId}>
    <table
      class="a2ui-dg"
      role={selectionMode !== 'none' ? 'grid' : undefined}
      aria-multiselectable={selectionMode === 'multi' ? 'true' : undefined}
    >
      <caption id={captionId} class="sr-only">
        {ariaLabel ?? (title || 'Operational data grid')}
      </caption>
      <thead>
        <tr>
          {#if selectionMode !== 'none'}
            <th scope="col" class="a2ui-dg-sel-col">
              {#if selectionMode === 'multi'}
                <label class="a2ui-dg-check-hit">
                  <input
                    bind:this={selectAllEl}
                    type="checkbox"
                    class="a2ui-dg-check"
                    checked={allVisibleSelected}
                    disabled={disabled || filteredRows.length === 0}
                    aria-label="Select all visible rows"
                    onchange={toggleSelectAll}
                  />
                </label>
              {:else}
                <span class="sr-only">Select</span>
              {/if}
            </th>
          {/if}
          {#each columns as col (col.key)}
            {@const isSorted = sortKey === col.key}
            {@const align = colAlign(col)}
            <th
              scope="col"
              style:text-align={align}
              aria-sort={isSorted ? (sortDirection === 'asc' ? 'ascending' : 'descending') : undefined}
            >
              {#if col.sortable !== false}
                <button
                  type="button"
                  class="a2ui-dg-sort-btn"
                  title="Sort by {col.label}"
                  onclick={() => toggleSort(col)}
                >
                  <span>{col.label}</span>
                  {#if isSorted}
                    <span class="a2ui-dg-arrow" aria-hidden="true">{sortDirection === 'asc' ? '↑' : '↓'}</span>
                  {/if}
                </button>
              {:else}
                {col.label}
              {/if}
            </th>
          {/each}
        </tr>
      </thead>
      <tbody bind:this={tbodyEl}>
        {#each pagedRows as entry, idx (entry.idKey)}
          {@const isSelected = selectedKeySet.has(entry.idKey)}
          {@const isActive = activeKey !== '' && activeKey === entry.idKey}
          <tr
            tabindex={idx === 0 || isActive ? 0 : -1}
            data-row-id={String(entry.id)}
            data-selected={isSelected ? 'true' : undefined}
            data-active={isActive ? 'true' : undefined}
            aria-selected={selectionMode !== 'none' ? isSelected : undefined}
            onclick={() => activateRow(entry.id)}
            onkeydown={(e) => handleRowKeydown(e, idx, entry.id)}
          >
            {#if selectionMode !== 'none'}
              <td class="a2ui-dg-sel-col" onclick={(e) => e.stopPropagation()}>
                <label class="a2ui-dg-check-hit">
                  <input
                    type={selectionMode === 'single' ? 'radio' : 'checkbox'}
                    name={selectionMode === 'single' ? `${uid}-sel` : undefined}
                    class="a2ui-dg-check"
                    checked={isSelected}
                    {disabled}
                    aria-label="Select row {String(entry.id)}"
                    onchange={() => toggleRowSelection(entry.id)}
                  />
                </label>
              </td>
            {/if}
            {#each columns as col, colIdx (col.key)}
              {@const raw = readFieldValue(entry.row, col.key)}
              {@const formatted = formatOperationalValue(raw, col.format)}
              {@const align = colAlign(col)}
              {#if colIdx === 0}
                <th scope="row" style:text-align={align} class:mono={col.format === 'mono'}>
                  {#if col.format === 'badge'}
                    <span class="a2ui-dg-badge" data-tone={badgeToneForValue(raw)}>{formatted}</span>
                  {:else}
                    {formatted}
                  {/if}
                </th>
              {:else}
                <td
                  style:text-align={align}
                  class:numeric={align === 'right' || col.format === 'number' || col.format === 'percent'}
                  class:mono={col.format === 'mono'}
                >
                  {#if col.format === 'badge'}
                    <span class="a2ui-dg-badge" data-tone={badgeToneForValue(raw)}>{formatted}</span>
                  {:else}
                    {formatted}
                  {/if}
                </td>
              {/if}
            {/each}
          </tr>
        {:else}
          <tr>
            <td colspan={columns.length + (selectionMode !== 'none' ? 1 : 0)} class="a2ui-dg-empty">
              {filterQuery.trim() ? `No rows match "${filterQuery.trim()}".` : emptyMessage}
            </td>
          </tr>
        {/each}
      </tbody>
    </table>
  </div>

  {#if totalPages > 1}
    <nav class="a2ui-dg-pager" aria-label="Grid pagination" data-testid="dg-pager">
      <span class="a2ui-dg-page-info">Page {clampedPage + 1} of {totalPages} ({filteredRows.length} rows)</span>
      <div class="a2ui-dg-pager-btns">
        <button type="button" class="a2ui-dg-tool-btn" disabled={clampedPage <= 0}
          onclick={() => { pageIndex = Math.max(0, clampedPage - 1); }}>Prev</button>
        <button type="button" class="a2ui-dg-tool-btn" disabled={clampedPage >= totalPages - 1}
          onclick={() => { pageIndex = Math.min(totalPages - 1, clampedPage + 1); }}>Next</button>
      </div>
    </nav>
  {/if}

  <div role="status" class="sr-only">{statusMessage}</div>
</div>

<style>
  .a2ui-dg-wrap {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
    min-inline-size: 0;
  }

  .a2ui-dg-toolbar { display: flex; align-items: center; justify-content: space-between; gap: var(--sp-2); flex-wrap: wrap; }
  .a2ui-dg-toolbar-left, .a2ui-dg-toolbar-right, .a2ui-dg-pager-btns { display: flex; align-items: center; gap: var(--sp-1h); flex-wrap: wrap; }
  .a2ui-dg-filter {
    min-block-size: 1.75rem; inline-size: clamp(8rem, 22vi, 13rem); padding: 0 var(--sp-2);
    border-radius: var(--r-sm); border: 1px solid var(--border); background: var(--bg);
    color: var(--text); font-size: var(--text-xs);
  }
  .a2ui-dg-tool-btn {
    min-block-size: 1.75rem; padding: 0 var(--sp-2); border-radius: var(--r-sm);
    border: 1px solid var(--border); background: var(--surface); color: var(--text-muted);
    font-size: var(--text-2xs); cursor: pointer;
  }
  .a2ui-dg-tool-btn:hover:not(:disabled) { color: var(--text); border-color: var(--accent-border); }
  .a2ui-dg-tool-btn:disabled { opacity: 0.45; cursor: not-allowed; }
  .a2ui-dg-pager { display: flex; align-items: center; justify-content: space-between; gap: var(--sp-2); flex-wrap: wrap; font-size: var(--text-2xs); color: var(--text-muted); }
  .a2ui-dg-page-info { font-family: var(--font-mono); }

  .a2ui-dg-title {
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text);
  }

  .a2ui-dg-count {
    font-size: var(--text-xs);
    font-family: var(--font-mono);
    color: var(--text-muted);
    padding: 0.125rem var(--sp-2);
    border-radius: var(--r-full);
    background: var(--surface);
    border: 1px solid var(--border-faint);
  }

  .a2ui-dg-count[data-has-selection='true'] {
    color: var(--accent);
    border-color: var(--accent-border);
    background: var(--accent-surface);
  }

  .a2ui-dg-scroll {
    overflow: auto;
    max-block-size: min(26rem, 70vh);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface-raised);
    container-type: inline-size;
  }

  .a2ui-dg-scroll:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 1px;
  }

  .a2ui-dg {
    width: 100%;
    border-collapse: separate;
    border-spacing: 0;
    font-size: var(--text-xs);
  }

  .a2ui-dg thead th {
    position: sticky;
    inset-block-start: 0;
    z-index: 2;
    background: var(--surface);
    color: var(--text-muted);
    font-weight: 600;
    border-block-end: 1px solid var(--border);
    padding: var(--sp-2) var(--sp-2h);
    white-space: nowrap;
  }

  .a2ui-dg thead th:has(> .a2ui-dg-sort-btn) {
    padding: 0;
  }

  .a2ui-dg-sort-btn {
    display: inline-flex;
    align-items: center;
    gap: 0.25rem;
    min-block-size: 2rem;
    width: 100%;
    padding: var(--sp-2) var(--sp-2h);
    border: 0;
    background: transparent;
    color: inherit;
    font: inherit;
    cursor: pointer;
    text-align: inherit;
  }

  .a2ui-dg-sort-btn:hover {
    color: var(--text);
  }

  .a2ui-dg-sort-btn:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: -2px;
  }

  .a2ui-dg-arrow {
    color: var(--accent);
  }

  .a2ui-dg tbody th,
  .a2ui-dg tbody td {
    padding: var(--sp-2) var(--sp-2h);
    border-block-end: 1px solid var(--border-faint);
    white-space: nowrap;
    font-weight: 400;
    color: var(--text);
  }

  .a2ui-dg tbody th { font-weight: 500; position: sticky; inset-inline-start: 0; z-index: 1; background: var(--surface-raised); }

  .a2ui-dg tbody tr {
    cursor: pointer;
  }

  .a2ui-dg tbody tr:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: -2px;
  }

  .a2ui-dg tbody tr:hover th,
  .a2ui-dg tbody tr:hover td {
    background: var(--wash-hover);
  }

  .a2ui-dg tbody tr[data-selected='true'] th,
  .a2ui-dg tbody tr[data-selected='true'] td {
    background: var(--accent-surface);
  }

  .a2ui-dg tbody tr[data-active='true'] th,
  .a2ui-dg tbody tr[data-active='true'] td {
    box-shadow: inset 0 -2px 0 0 var(--accent);
  }

  .a2ui-dg tbody tr:last-child th,
  .a2ui-dg tbody tr:last-child td {
    border-block-end: 0;
  }

  .a2ui-dg-sel-col {
    inline-size: 2.5rem;
    padding: 0 !important;
    text-align: center;
  }

  .a2ui-dg-check-hit {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-inline-size: 2.25rem;
    min-block-size: 2.25rem;
    cursor: pointer;
  }

  @media (pointer: coarse) {
    .a2ui-dg-check-hit {
      min-inline-size: 2.75rem;
      min-block-size: 2.75rem;
    }
  }

  .a2ui-dg-check {
    accent-color: var(--accent);
    inline-size: 1rem;
    block-size: 1rem;
    margin: 0;
    cursor: pointer;
  }

  .a2ui-dg-check:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }

  .numeric {
    font-variant-numeric: tabular-nums;
  }

  .mono {
    font-family: var(--font-mono);
  }

  .a2ui-dg-badge {
    display: inline-flex;
    align-items: center;
    padding: 0.1rem var(--sp-2);
    border-radius: var(--r-full);
    font-size: var(--text-2xs);
    font-weight: 600;
    background: var(--surface);
    border: 1px solid var(--border-faint);
    color: var(--text-muted);
  }

  .a2ui-dg-badge[data-tone='ok'] {
    color: var(--ok);
    border-color: color-mix(in srgb, var(--ok) 35%, transparent);
    background: color-mix(in srgb, var(--ok) 12%, transparent);
  }

  .a2ui-dg-badge[data-tone='warn'] {
    color: var(--warn);
    border-color: color-mix(in srgb, var(--warn) 35%, transparent);
    background: color-mix(in srgb, var(--warn) 12%, transparent);
  }

  .a2ui-dg-badge[data-tone='err'] {
    color: var(--err);
    border-color: color-mix(in srgb, var(--err) 35%, transparent);
    background: color-mix(in srgb, var(--err) 12%, transparent);
  }

  .a2ui-dg-badge[data-tone='info'] {
    color: var(--accent);
    border-color: var(--accent-border);
    background: var(--accent-surface);
  }

  .a2ui-dg-empty {
    text-align: center;
    color: var(--text-muted);
    padding: var(--sp-4) !important;
  }

  .sr-only {
    position: absolute;
    inline-size: 1px;
    block-size: 1px;
    padding: 0;
    margin: -1px;
    overflow: hidden;
    clip-path: inset(50%);
    white-space: nowrap;
    border: 0;
  }
</style>
