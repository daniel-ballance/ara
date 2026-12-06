import type { AutonomyMode } from './appTypes';

interface CoDriverInput {
  moduleId: string;
  moduleTitle: string;
  viewId?: string;
  pageState: Record<string, unknown>;
  pageRev: number;
  autonomyMode: AutonomyMode;
}

export interface ContextChip {
  kind: 'module' | 'selection' | 'record' | 'filters' | 'observe';
  label: string;
  details?: string[];
}

export function buildCodriverContext(input: CoDriverInput) {
  const { moduleId, moduleTitle, viewId = '', pageState, pageRev, autonomyMode } = input;
  const chips: ContextChip[] = [];
  if (moduleTitle.trim()) chips.push({ kind: 'module', label: moduleTitle });
  const isId = (value: unknown): value is string | number =>
    (typeof value === 'string' && Boolean(value.trim())) || typeof value === 'number';
  const selection = Array.isArray(pageState.selection) ? pageState.selection.filter(isId) : [];
  if (selection.length) chips.push({
    kind: 'selection', label: `${selection.length} selected`, details: selection.slice(0, 5).map(String),
  });
  const record = pageState.activeRecord;
  if (isId(record)) chips.push({ kind: 'record', label: `Record ${String(record)}` });
  const filters = pageState.filters;
  if (filters && typeof filters === 'object' && !Array.isArray(filters)) {
    const entries = Object.entries(filters).filter(([, value]) =>
      value !== null && value !== undefined && value !== '' && (!Array.isArray(value) || value.length));
    if (entries.length) chips.push({
      kind: 'filters',
      label: `${entries.length} ${entries.length === 1 ? 'filter' : 'filters'}`,
      details: entries.map(([key, value]) => `${key}: ${typeof value === 'object' ? JSON.stringify(value) : String(value)}`),
    });
  }
  if (autonomyMode === 'observe') chips.push({ kind: 'observe', label: 'Observe · read-only' });
  return { chips, payload: { moduleId, viewId, pageRev } };
}
