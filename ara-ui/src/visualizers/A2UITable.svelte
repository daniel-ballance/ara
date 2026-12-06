<script lang="ts">
  import { formatVizValue } from './format';

  export interface TableColumn {
    key: string;
    label: string;
    align?: 'left' | 'right' | 'center';
    format?: 'text' | 'number' | 'percent' | 'currency' | 'compact' | 'bar';
    max?: number;
  }

  interface Props {
    title?: string;
    columns: TableColumn[];
    rows: Record<string, unknown>[];
    sortable?: boolean;
    defaultSort?: { key: string; dir?: 'asc' | 'desc' };
    searchable?: boolean;
    compact?: boolean;
    maxHeight?: number;
    style?: string;
    ariaLabel?: string;
  }

  let {
    title = '',
    columns,
    rows,
    sortable = true,
    defaultSort,
    searchable = false,
    compact = false,
    maxHeight,
    style,
    ariaLabel,
  }: Props = $props();

  let sortKey = $state<string | null>(null);
  let sortDir = $state<'asc' | 'desc'>('asc');
  let filterText = $state('');

  $effect(() => {
    if (defaultSort?.key) {
      sortKey = defaultSort.key;
      sortDir = defaultSort.dir === 'desc' ? 'desc' : 'asc';
    }
  });

  function toggleSort(key: string) {
    if (!sortable) return;
    if (sortKey === key) {
      sortDir = sortDir === 'asc' ? 'desc' : 'asc';
    } else {
      sortKey = key;
      sortDir = 'desc';
    }
  }

  const barMaxByCol = $derived.by(() => {
    const map: Record<string, number> = {};
    for (const col of columns) {
      if (col.format !== 'bar') continue;
      if (typeof col.max === 'number' && col.max > 0) {
        map[col.key] = col.max;
      } else {
        let best = 0;
        for (const r of rows) {
          const v = r?.[col.key];
          if (typeof v === 'number' && Number.isFinite(v) && v > best) best = v;
        }
        map[col.key] = best || 1;
      }
    }
    return map;
  });

  const visibleRows = $derived.by(() => {
    const q = filterText.trim().toLowerCase();
    let list = Array.isArray(rows) ? rows.filter((r) => r && typeof r === 'object') : [];
    if (q) {
      list = list.filter((row) =>
        columns.some((col) => {
          const v = row[col.key];
          return v !== null && v !== undefined && String(v).toLowerCase().includes(q);
        }),
      );
    }
    if (sortKey) {
      const k = sortKey;
      const mult = sortDir === 'asc' ? 1 : -1;
      list = [...list].sort((a, b) => {
        const av = a[k];
        const bv = b[k];
        if (typeof av === 'number' && typeof bv === 'number') return (av - bv) * mult;
        return String(av ?? '').localeCompare(String(bv ?? ''), undefined, { numeric: true }) * mult;
      });
    }
    return list;
  });
</script>

<div class="a2ui-tbl-wrap" class:compact {style}>
  {#if title || searchable}
    <div class="a2ui-tbl-toolbar">
      {#if title}
        <span class="a2ui-tbl-title">{title}</span>
      {/if}
      {#if searchable}
        <input
          class="a2ui-tbl-search"
          type="search"
          placeholder="Filter rows…"
          bind:value={filterText}
          aria-label="Filter {title || 'table'} rows"
        />
      {/if}
    </div>
  {/if}

  <div
    class="a2ui-tbl-scroll"
    role="region"
    aria-label={ariaLabel ?? (title || 'Data table')}
    style={maxHeight ? `max-block-size:${maxHeight}px;` : undefined}
  >
    <table class="a2ui-tbl">
      <thead>
        <tr>
          {#each columns as col (col.key)}
            <th
              style:text-align={col.align ?? (col.format && col.format !== 'text' && col.format !== 'bar' ? 'right' : 'left')}
              aria-sort={sortKey === col.key ? (sortDir === 'asc' ? 'ascending' : 'descending') : 'none'}
            >
              {#if sortable}
                <button type="button" class="a2ui-tbl-sort-btn" onclick={() => toggleSort(col.key)}>
                  <span>{col.label}</span>
                  {#if sortKey === col.key}
                    <span class="a2ui-tbl-arrow" aria-hidden="true">{sortDir === 'asc' ? '↑' : '↓'}</span>
                  {/if}
                </button>
              {:else}
                {col.label}
              {/if}
            </th>
          {/each}
        </tr>
      </thead>
      <tbody>
        {#each visibleRows as row, rIdx (rIdx)}
          <tr>
            {#each columns as col (col.key)}
              {@const raw = row[col.key]}
              {@const align = col.align ?? (col.format && col.format !== 'text' && col.format !== 'bar' ? 'right' : 'left')}
              <td style:text-align={align} class:numeric={align === 'right' || col.format === 'number' || col.format === 'percent' || col.format === 'currency' || col.format === 'compact'}>
                {#if col.format === 'bar' && typeof raw === 'number' && Number.isFinite(raw)}
                  {@const pct = Math.max(0, Math.min(100, (raw / (barMaxByCol[col.key] || 1)) * 100))}
                  <div class="a2ui-tbl-bar-cell">
                    <div class="a2ui-tbl-bar-track">
                      <div class="a2ui-tbl-bar-fill" style="inline-size:{pct.toFixed(1)}%;"></div>
                    </div>
                    <span class="a2ui-tbl-bar-val">{formatVizValue(raw, 'number')}</span>
                  </div>
                {:else}
                  {formatVizValue(raw, col.format)}
                {/if}
              </td>
            {/each}
          </tr>
        {:else}
          <tr>
            <td colspan={columns.length} class="a2ui-tbl-empty">No matching rows.</td>
          </tr>
        {/each}
      </tbody>
    </table>
  </div>
</div>

<style>
  .a2ui-tbl-wrap {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
  }

  .a2ui-tbl-toolbar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    flex-wrap: wrap;
  }

  .a2ui-tbl-title {
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text);
  }

  .a2ui-tbl-search {
    font: inherit;
    font-size: var(--text-xs);
    padding: 0.25rem 0.55rem;
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--surface-raised);
    color: var(--text);
    inline-size: min(14rem, 100%);
  }

  .a2ui-tbl-scroll {
    overflow: auto;
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface-raised);
  }

  .a2ui-tbl {
    width: 100%;
    border-collapse: collapse;
    font-size: var(--text-xs);
  }

  .a2ui-tbl th,
  .a2ui-tbl td {
    padding: var(--sp-2) var(--sp-2h);
    border-block-end: 1px solid var(--border-faint);
    white-space: nowrap;
  }

  .a2ui-tbl-wrap.compact .a2ui-tbl th,
  .a2ui-tbl-wrap.compact .a2ui-tbl td {
    padding: var(--sp-1) var(--sp-2);
  }

  .a2ui-tbl th {
    position: sticky;
    inset-block-start: 0;
    background: var(--surface);
    color: var(--text-muted);
    font-weight: 600;
    z-index: 1;
  }

  .a2ui-tbl tbody tr:last-child td {
    border-block-end: none;
  }

  .a2ui-tbl tbody tr:hover td {
    background: var(--wash-hover);
  }

  .a2ui-tbl td.numeric {
    font-variant-numeric: tabular-nums;
  }

  .a2ui-tbl-sort-btn {
    display: inline-flex;
    align-items: center;
    gap: 0.25rem;
    border: none;
    background: transparent;
    color: inherit;
    font: inherit;
    cursor: pointer;
    padding: 0;
  }

  .a2ui-tbl-sort-btn:hover {
    color: var(--text);
  }

  .a2ui-tbl-arrow {
    color: var(--accent);
  }

  .a2ui-tbl-bar-cell {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    min-inline-size: 6rem;
  }

  .a2ui-tbl-bar-track {
    flex: 1;
    block-size: 0.45rem;
    border-radius: var(--r-full);
    background: var(--wash-hover);
    overflow: hidden;
  }

  .a2ui-tbl-bar-fill {
    block-size: 100%;
    border-radius: var(--r-full);
    background: var(--accent);
  }

  .a2ui-tbl-bar-val {
    font-variant-numeric: tabular-nums;
    color: var(--text-muted);
  }

  .a2ui-tbl-empty {
    text-align: center;
    color: var(--text-muted);
    padding: var(--sp-4) !important;
  }
</style>
