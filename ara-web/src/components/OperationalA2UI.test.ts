import { render } from 'svelte/server';
import { describe, expect, it } from 'vitest';
import A2UIActionForm from '@ara/ui/operational/form';
import A2UIDataGrid from '@ara/ui/operational/grid';
import A2UIRecordView from '@ara/ui/operational/record';
import OperationalSurface from '@ara/ui/operational/surface';
import type { A2UIComponentDef } from '@ara/ui/protocol/surface';
import {
  badgeToneForValue,
  formatOperationalValue,
  normalizeRowId,
  readFieldValue,
} from '@ara/ui/operational/format';
import CanvasToolConfirmDialog from './CanvasToolConfirmDialog.svelte';

describe('A2UIDataGrid', () => {
  it('renders semantic table with explicit rowKey IDs, multi-select, active row, and safe HTML escaping', () => {
    const { body } = render(A2UIDataGrid, {
      props: {
        title: 'Fleet Devices',
        rowKey: 'id',
        selectionMode: 'multi',
        selectedIds: [1, 3],
        activeRowId: 3,
        sortBy: 'name',
        sortDir: 'asc',
        columns: [
          { key: 'name', label: 'Device', sortable: true },
          { key: 'site.slug', label: 'Site', format: 'mono', sortable: true },
          { key: 'status', label: 'Status', format: 'badge', sortable: false },
        ],
        rows: [
          { id: 3, name: 'fra-rt-01', site: { slug: 'fra' }, status: 'staged' },
          { id: 1, name: '<img src=x onerror=alert(1)>', site: { slug: 'nyc' }, status: 'active' },
        ],
      },
    });

    expect(body).toContain('role="region"');
    expect(body).toContain('aria-multiselectable="true"');
    expect(body).toContain('2 selected');
    expect(body).toContain('aria-sort="ascending"');
    // Unsorted columns must not carry aria-sort="none".
    expect(body).not.toContain('aria-sort="none"');
    expect(body).toContain('data-row-id="1"');
    expect(body).toContain('data-row-id="3"');
    expect(body).toContain('data-selected="true"');
    expect(body).toContain('data-active="true"');
    expect(body).toContain('Select all visible rows');
    expect(body).toContain('Select row 1');
    expect(body).toContain('data-tone="ok"');
    expect(body).toContain('data-tone="warn"');
    // Trusted text formatting must escape raw HTML.
    expect(body).not.toContain('<img src=x');
    expect(body).toContain('&lt;img src=x onerror=alert(1)');
  });

  it('renders custom emptyMessage when no valid keyed rows exist', () => {
    const { body } = render(A2UIDataGrid, {
      props: {
        rowKey: 'id',
        columns: [{ key: 'name', label: 'Device' }],
        rows: [],
        emptyMessage: 'No devices match filter.',
      },
    });
    expect(body).toContain('No devices match filter.');
  });
});

describe('A2UIRecordView', () => {
  it('renders named sections with definition lists and nested field resolution', () => {
    const { body } = render(A2UIRecordView, {
      props: {
        title: 'nyc-sw-01',
        subtitle: 'Core Switch',
        status: 'active',
        record: {
          id: 1,
          site: { name: 'New York DC1' },
          serial: 'SN-1001',
          utilization: 42.5,
        },
        sections: [
          {
            title: 'Identity',
            fields: [
              { key: 'site.name', label: 'Site' },
              { key: 'serial', label: 'Serial', format: 'mono' },
              { key: 'utilization', label: 'Port Util', format: 'percent' },
            ],
          },
        ],
      },
    });
    expect(body).toContain('nyc-sw-01');
    expect(body).toContain('Identity');
    expect(body).toContain('<dl');
    expect(body).toContain('New York DC1');
    expect(body).toContain('SN-1001');
    expect(body).toContain('42.5%');
    expect(body).toContain('data-tone="ok"');
  });

  it('marks loading state with aria-busy and renders emptyMessage when record is null', () => {
    const loading = render(A2UIRecordView, {
      props: { record: null, sections: [], loading: true },
    }).body;
    expect(loading).toContain('aria-busy="true"');
    expect(loading).toContain('Loading record details');

    const empty = render(A2UIRecordView, {
      props: { record: null, sections: [], emptyMessage: 'Pick a device.' },
    }).body;
    expect(empty).toContain('Pick a device.');
  });
});

describe('A2UIActionForm', () => {
  it('renders revision badge and schema-driven controls (radios for 2-5 enums, select for 6+, integer, JSON)', () => {
    const { body } = render(A2UIActionForm, {
      props: {
        title: 'Maintenance Window',
        description: 'Pause before applying status changes.',
        revision: 3,
        hasAction: true,
        submitLabel: 'Preview Maintenance',
        inputSchema: {
          type: 'object',
          required: ['target_status', 'reason'],
          properties: {
            target_status: {
              type: 'string',
              title: 'Target Status',
              enum: ['active', 'staged', 'offline'],
            },
            region: {
              type: 'string',
              title: 'Region',
              enum: ['us-east', 'us-west', 'eu-west', 'eu-central', 'ap-south', 'ap-east'],
            },
            batch_size: { type: 'integer', title: 'Batch Size', minimum: 1, maximum: 50 },
            dry_run: { type: 'boolean', title: 'Dry Run Only' },
            device_ids: { type: 'array', title: 'Device IDs' },
            reason: { type: 'string', title: 'Reason' },
          },
        },
        values: { target_status: 'staged', batch_size: 6, device_ids: [1, 2] },
      },
    });

    expect(body).toContain('rev 3');
    expect(body).toContain('<fieldset');
    expect(body).toContain('type="radio"');
    expect(body).toContain('<select');
    expect(body).toContain('inputmode="numeric"');
    expect(body).toContain('type="checkbox"');
    expect(body).toContain('<textarea');
    expect(body).toContain('Preview Maintenance');
    expect(body).toContain('type="submit"');
  });
});

describe('CanvasToolConfirmDialog dry-run preview', () => {
  it('displays dry-run summary, explicit targets, pause badge, and planDigest', () => {
    const { body } = render(CanvasToolConfirmDialog, {
      props: {
        pending: {
          requestGen: 1,
          projectId: 'p1',
          threadId: 't1',
          instanceId: 'sf_1',
          surfaceId: 'maint',
          actionId: 'schedule',
          sourceComponentId: 'btn',
          action: {
            name: 'schedule',
            surfaceId: 'maint',
            sourceComponentId: 'btn',
            timestamp: '2026-12-06T00:00:00Z',
            context: {},
          },
          confirmation: {
            tool: 'trigger_flow_execution',
            server: 'kestra',
            title: 'Schedule Maintenance Window',
            args: { namespace: 'ops', flow_id: 'device-maintenance-window' },
            destructive: true,
            trustedTemplate: true,
            confirmationToken: 'tok-preview-1',
            planDigest: 'sha256:abcdef0123456789',
            preview: {
              summary: 'Will pause before modifying 6 devices.',
              will_pause: true,
              targets: [
                { id: 1, name: 'nyc-sw-01', current_status: 'active' },
                { id: 2, name: 'nyc-sw-02', current_status: 'active' },
              ],
            },
          },
        },
        onConfirm: () => {},
        onCancel: () => {},
      },
    });

    expect(body).toContain('Dry-Run Preview');
    expect(body).toContain('Pauses for approval');
    expect(body).toContain('Will pause before modifying 6 devices.');
    expect(body).toContain('nyc-sw-01');
    expect(body).toContain('nyc-sw-02');
    expect(body).toContain('Plan Digest');
    expect(body).toContain('sha256:abcdef0123456789');
  });
});

describe('operationalFormat helpers', () => {
  it('resolves nested fields, normalizes row keys, and maps tones safely', () => {
    expect(readFieldValue({ site: { slug: 'nyc' } }, 'site.slug')).toBe('nyc');
    expect(readFieldValue({ a: 1 }, 'missing.path')).toBeUndefined();
    expect(normalizeRowId({ id: 42 }, 'id')).toBe(42);
    expect(normalizeRowId({ id: '' }, 'id')).toBeNull();
    expect(formatOperationalValue(null, 'text')).toBe('—');
    expect(formatOperationalValue(true, 'text')).toBe('Yes');
    expect(badgeToneForValue('PAUSED')).toBe('warn');
    expect(badgeToneForValue('SUCCESS')).toBe('ok');
    expect(badgeToneForValue('FAILED')).toBe('err');
  });
});


function renderConsole(
  children: A2UIComponentDef[],
  dataModel: Record<string, unknown> = {},
  nested: A2UIComponentDef[] = [],
) {
  const root: A2UIComponentDef = { id: 'root', component: 'Column', children: children.map((child) => child.id) };
  const { body } = render(OperationalSurface, {
    props: {
      surface: {
        surfaceId: 'console', catalogId: '', sendDataModel: false, deleted: false, dataModel,
        components: Object.fromEntries([root, ...children, ...nested].map((child) => [child.id, child])),
      },
      onAction: () => {},
      onDataChange: () => {},
    },
  });
  return body;
}

describe('shared A2UI visualizers in the operational console', () => {
  it('renders bound metrics, tables, code, and the active tab child', () => {
    const body = renderConsole([
      { id: 'metric', component: 'Metric', label: 'Hosts', value: { '@path': '/count' }, delta: '+2' },
      { id: 'table', component: 'Table', rows: { '@path': '/rows' }, columns: [{ key: 'name', label: 'Device' }] },
      { id: 'code', component: 'CodeBlock', code: '<report>', language: 'xml' },
      { id: 'tabs', component: 'Tabs', tabs: [{ title: 'Summary', child: 'nested' }] },
    ], { count: 17, rows: [{ name: 'router-01' }] }, [
      { id: 'nested', component: 'Text', text: 'Tab contents' },
    ]);
    expect(body).toContain('a2ui-metric');
    expect(body).toContain('>17<');
    expect(body).toContain('+2');
    expect(body).toContain('<table');
    expect(body).toContain('router-01');
    expect(body).toContain('aria-label="Copy code"');
    expect(body).toMatch(/<code[^>]*>&lt;report(?:>|&gt;)<\/code>/);
    expect(body).not.toContain('<report>');
    expect(body).toContain('role="tabpanel"');
    expect(body).toMatch(/role="tabpanel"[^>]*>[\s\S]*Tab contents/);
  });

  it('blocks remote sources in the console and keeps local and data URLs', () => {
    const body = renderConsole([
      { id: 'remote', component: 'Image', url: 'https://example.test/photo.png' },
      { id: 'network', component: 'AudioPlayer', url: '//example.test/sound.ogg' },
      { id: 'relative', component: 'Image', url: './local.png' },
      { id: 'video', component: 'Video', url: '/assets/local.mp4', posterUrl: 'https://example.test/poster.png' },
      { id: 'data', component: 'Image', url: 'data:image/png;base64,AAAA' },
    ]);
    expect(body.match(/Remote media blocked by console CSP/g)).toHaveLength(2);
    expect(body).not.toContain('example.test');
    expect(body).toContain('src="./local.png"');
    expect(body).toContain('src="/assets/local.mp4"');
    expect(body).toContain('src="data:image/png;base64,AAAA"');
  });

  it('uses a labeled native select for large single-choice sets and exposes switches', () => {
    const options = Array.from({ length: 7 }, (_, i) => ({ value: String(i), label: 'Option ' + i }));
    const body = renderConsole([
      { id: 'many', component: 'ChoicePicker', label: 'Target', options, value: { '@path': '/selected' } },
      { id: 'few', component: 'ChoicePicker', options: options.slice(0, 6) },
      { id: 'toggle', component: 'CheckBox', variant: 'switch', label: 'Follow', value: true },
    ], { selected: ['4'] });
    expect(body.match(/<select/g)).toHaveLength(1);
    expect(body).toMatch(/<label[^>]+for="([^"]+)"[^>]*>Target<\/label>[\s\S]*<select[^>]+id="\1"/);
    expect(body).toMatch(/<option(?=[^>]*value="4")(?=[^>]*selected)[^>]*>Option 4/);
    expect(body.match(/type="radio"/g)).toHaveLength(6);
    expect(body).toMatch(/<input[^>]+type="checkbox"[^>]+role="switch"[^>]+checked/);
  });
});
