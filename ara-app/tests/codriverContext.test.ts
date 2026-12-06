import { describe, expect, it } from 'vitest';
import { buildCodriverContext } from '../src/renderer/src/lib/codriverContext';
import { codriverThreadId } from '../src/renderer/src/lib/copilotClient';

describe('CoDriver context', () => {
  it('shows bounded selection, record, filter and Observe chips while forwarding view identity and revision only', () => {
    const context = buildCodriverContext({
      moduleId: 'fleet', moduleTitle: 'Fleet', viewId: 'win-7', pageRev: 21, autonomyMode: 'observe',
      pageState: { selection: [1, 2, 3, 4, 5, 6], activeRecord: 0, filters: { status: 'Ready', search: '' } },
    });
    expect(context.chips).toEqual([
      { kind: 'module', label: 'Fleet' },
      { kind: 'selection', label: '6 selected', details: ['1', '2', '3', '4', '5'] },
      { kind: 'record', label: 'Record 0' },
      { kind: 'filters', label: '1 filter', details: ['status: Ready'] },
      { kind: 'observe', label: 'Observe · read-only' },
    ]);
    expect(context.payload).toEqual({ moduleId: 'fleet', viewId: 'win-7', pageRev: 21 });
  });

  it('omits empty chips and produces session IDs the daemon accepts', () => {
    expect(buildCodriverContext({
      moduleId: '', moduleTitle: '', pageRev: 0, autonomyMode: 'assist',
      pageState: { selection: [], activeRecord: null, filters: { state: [] } },
    }).chips).toEqual([]);
    expect(codriverThreadId('fleet-ops', 'win-2')).toBe('codriver-fleet-ops-win-2');
    expect(codriverThreadId('fleet.ops', 'win/2')).toMatch(/^codriver-[A-Za-z0-9_-]+$/);
    expect(codriverThreadId('fleet-win', '9')).not.toBe(codriverThreadId('fleet', 'win-9'));
  });
});
