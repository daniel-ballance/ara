/**
 * Shared trusted formatters and field helpers for operational A2UI components
 * (`DataGrid`, `RecordView`, `ActionForm`). Never emits raw HTML.
 */

export type OperationalFieldFormat = 'text' | 'number' | 'percent' | 'badge' | 'date' | 'mono';

export type BadgeTone = 'ok' | 'warn' | 'err' | 'info' | 'neutral';

export function readFieldValue(record: Record<string, unknown> | null | undefined, key: string): unknown {
  if (!record || typeof record !== 'object') return undefined;
  if (Object.prototype.hasOwnProperty.call(record, key)) return record[key];
  if (!key.includes('.')) return undefined;
  let current: unknown = record;
  for (const segment of key.split('.')) {
    if (!current || typeof current !== 'object' || Array.isArray(current)) return undefined;
    const obj = current as Record<string, unknown>;
    if (!Object.prototype.hasOwnProperty.call(obj, segment)) return undefined;
    current = obj[segment];
  }
  return current;
}

export function formatOperationalValue(value: unknown, format?: OperationalFieldFormat | string): string {
  if (value === null || value === undefined || value === '') return '—';
  if (format === 'date') {
    if (typeof value === 'string' || typeof value === 'number') {
      const ts = Date.parse(String(value));
      if (Number.isFinite(ts)) {
        return new Date(ts).toLocaleString(undefined, {
          year: 'numeric',
          month: 'short',
          day: '2-digit',
          hour: '2-digit',
          minute: '2-digit',
        });
      }
    }
    return String(value);
  }
  if (typeof value === 'number' && Number.isFinite(value)) {
    if (format === 'percent') {
      return `${value.toLocaleString(undefined, { maximumFractionDigits: 1 })}%`;
    }
    if (format === 'mono') return String(value);
    return value.toLocaleString(undefined, { maximumFractionDigits: 2 });
  }
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (typeof value === 'object') {
    if ('label' in value && typeof (value as { label?: unknown }).label === 'string') {
      return (value as { label: string }).label;
    }
    if ('name' in value && typeof (value as { name?: unknown }).name === 'string') {
      return (value as { name: string }).name;
    }
    try {
      return JSON.stringify(value);
    } catch {
      return '[object]';
    }
  }
  return String(value);
}

export function badgeToneForValue(value: unknown): BadgeTone {
  const norm = formatOperationalValue(value, 'text').trim().toLowerCase();
  if (!norm || norm === '—') return 'neutral';
  if (['active', 'success', 'ok', 'healthy', 'online', 'ready', 'passed', 'approved'].includes(norm)) {
    return 'ok';
  }
  if (['paused', 'warning', 'degraded', 'staged', 'planned', 'maintenance', 'pending', 'running'].includes(norm)) {
    return 'warn';
  }
  if (['failed', 'error', 'offline', 'decommissioning', 'killed', 'critical', 'denied'].includes(norm)) {
    return 'err';
  }
  if (['inventory', 'created', 'queued', 'info'].includes(norm)) {
    return 'info';
  }
  return 'neutral';
}

export function normalizeRowId(row: Record<string, unknown>, rowKey: string): string | number | null {
  const raw = readFieldValue(row, rowKey);
  if (typeof raw === 'number' && Number.isFinite(raw)) return raw;
  if (typeof raw === 'string' && raw.length > 0) return raw;
  return null;
}

export function rowIdKey(id: string | number | null | undefined): string {
  if (id === null || id === undefined) return '';
  return `${typeof id}:${String(id)}`;
}

export interface CsvColumnLike {
  key: string;
  label: string;
  format?: OperationalFieldFormat;
}

export function rowMatchesFilter(
  row: Record<string, unknown>,
  rowId: string | number,
  columns: readonly CsvColumnLike[],
  query: string,
): boolean {
  const needle = query.trim().toLowerCase();
  if (!needle) return true;
  if (String(rowId).toLowerCase().includes(needle)) return true;
  for (const col of columns) {
    const raw = readFieldValue(row, col.key);
    const formatted = formatOperationalValue(raw, col.format).toLowerCase();
    if (formatted.includes(needle)) return true;
  }
  return false;
}

const CSV_FORMULA_PREFIX = /^[=+\-@\t\r]/;

function escapeCsvCell(raw: string): string {
  const safe = CSV_FORMULA_PREFIX.test(raw) ? `'${raw}` : raw;
  if (/[",\r\n]/.test(safe)) {
    return `"${safe.replace(/"/g, '""')}"`;
  }
  return safe;
}

export function serializeRowsToCsv(
  columns: readonly CsvColumnLike[],
  rows: readonly Record<string, unknown>[],
): string {
  const header = columns.map((col) => escapeCsvCell(col.label)).join(',');
  const lines = rows.map((row) =>
    columns
      .map((col) => {
        const raw = readFieldValue(row, col.key);
        const text = raw === null || raw === undefined ? '' : formatOperationalValue(raw, col.format);
        return escapeCsvCell(text === '—' ? '' : text);
      })
      .join(','),
  );
  return [header, ...lines].join('\r\n') + '\r\n';
}

export function safeCsvFilename(title: string): string {
  const slug = title
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-|-$/g, '')
    .slice(0, 48);
  return `${slug || 'data-export'}.csv`;
}
