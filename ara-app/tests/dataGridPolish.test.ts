// @vitest-environment happy-dom
import { flushSync, mount, unmount } from 'svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { safeCsvFilename, serializeRowsToCsv } from '@ara/ui/operational/format';
import A2UIDataGrid from '@ara/ui/operational/grid';
import type { AraAppStore } from '../src/renderer/src/lib/appStore.svelte';
import { handleDesktopShortcut } from '../src/renderer/src/lib/shortcuts';

const mounted: Array<{ target: HTMLElement; app: ReturnType<typeof mount> }> = [];

afterEach(async () => {
  for (const entry of mounted.splice(0)) {
    await unmount(entry.app);
    entry.target.remove();
  }
  document.body.innerHTML = '';
});

describe('DataGrid search, pagination, and safe CSV export', () => {
  it('filters rows, scopes select-all to filtered matches, and paginates beyond pageSize', () => {
    const selected: Array<string | number>[] = [];
    const rows = Array.from({ length: 8 }, (_, idx) => ({
      id: idx + 1,
      name: idx < 2 ? `fra-rt-0${idx + 1}` : `nyc-sw-0${idx}`,
      site: idx < 2 ? 'fra-edge' : 'nyc-core',
      status: idx === 1 ? 'staged' : 'active',
    }));

    const target = document.createElement('div');
    document.body.append(target);
    const app = mount(A2UIDataGrid, {
      target,
      props: {
        title: 'Fleet Devices',
        rowKey: 'id',
        selectionMode: 'multi',
        pageSize: 5,
        columns: [
          { key: 'name', label: 'Device' },
          { key: 'site', label: 'Site', format: 'mono' },
          { key: 'status', label: 'Status', format: 'badge' },
        ],
        rows,
        selectedIds: [],
        onSelectionChange: (ids) => selected.push(ids),
      },
    });
    mounted.push({ target, app });
    flushSync();

    // Page 1 shows 5 of 8 rows with pagination controls.
    expect(target.querySelectorAll('tbody tr[data-row-id]')).toHaveLength(5);
    expect(target.querySelector('[data-testid="dg-pager"]')?.textContent).toContain('Page 1 of 2');

    // Click Next to view remaining 3 rows.
    const nextBtn = [...target.querySelectorAll<HTMLButtonElement>('[data-testid="dg-pager"] button')].find((b) => b.textContent === 'Next')!;
    flushSync(() => nextBtn.click());
    expect(target.querySelectorAll('tbody tr[data-row-id]')).toHaveLength(3);
    expect(target.querySelector('[data-testid="dg-pager"]')?.textContent).toContain('Page 2 of 2');

    // Filter down to fra-edge -> 2 matching rows, pager hides, select-all picks only [1, 2].
    const filter = target.querySelector<HTMLInputElement>('[data-testid="dg-filter-input"]')!;
    flushSync(() => {
      filter.value = 'fra-edge';
      filter.dispatchEvent(new Event('input', { bubbles: true }));
    });
    expect(target.querySelectorAll('tbody tr[data-row-id]')).toHaveLength(2);
    expect(target.querySelector('[data-testid="dg-filter-count"]')?.textContent).toBe('2 of 8');
    expect(target.querySelector('[data-testid="dg-pager"]')).toBeNull();

    const selectAll = target.querySelector<HTMLInputElement>('thead input[type="checkbox"]')!;
    flushSync(() => selectAll.click());
    expect(selected.at(-1)).toEqual([1, 2]);
  });

  it('neutralizes spreadsheet formula prefixes and quotes RFC 4180 CSV cells', () => {
    const csv = serializeRowsToCsv(
      [
        { key: 'name', label: 'Name' },
        { key: 'note', label: 'Note' },
      ],
      [
        { name: '=HYPERLINK("http://evil")', note: 'line, "quoted"' },
        { name: '+cmd', note: '-1' },
        { name: '@sum', note: null },
      ],
    );
    expect(csv).toBe(
      'Name,Note\r\n'
      + '"\'=HYPERLINK(""http://evil"")","line, ""quoted"""\r\n'
      + '\'+cmd,\'-1\r\n'
      + '\'@sum,\r\n',
    );
    expect(safeCsvFilename('Live Fleet / Ops!')).toBe('live-fleet-ops.csv');
  });
});

describe('Desktop keyboard shortcuts', () => {
  it('dispatches global shortcuts and respects open modal dialogs', () => {
    const store = {
      omnibarOpen: false,
      connectionsOpen: false,
      workspace: { kind: 'module', moduleId: 'fleet-ops' },
      templates: [
        { name: 'fleet-ops', title: 'Fleet Ops' },
        { name: 'fleet-osquery', title: 'Fleet osquery' },
      ],
      openNewChat: vi.fn(),
      openModule: vi.fn(),
      toggleCopilot: vi.fn(),
      toggleAudit: vi.fn(),
    } as unknown as AraAppStore;

    const fire = (key: string, opts: { ctrlKey?: boolean; shiftKey?: boolean } = {}) => {
      const ev = new KeyboardEvent('keydown', { key, ctrlKey: true, ...opts, cancelable: true });
      return handleDesktopShortcut(ev, store);
    };

    expect(fire('n')).toBe(true);
    expect(store.openNewChat).toHaveBeenCalledTimes(1);

    expect(fire(',')).toBe(true);
    expect(store.connectionsOpen).toBe(true);

    expect(fire('c', { shiftKey: true })).toBe(true);
    expect(store.toggleCopilot).toHaveBeenCalledTimes(1);

    expect(fire('a', { shiftKey: true })).toBe(true);
    expect(store.toggleAudit).toHaveBeenCalledTimes(1);

    expect(fire('2')).toBe(true);
    expect(store.openModule).toHaveBeenCalledWith('fleet-osquery');

    // Open modal dialog blocks non-omnibar shortcuts.
    const dlg = document.createElement('dialog');
    dlg.setAttribute('open', '');
    document.body.append(dlg);
    expect(fire('n')).toBe(false);
    expect(store.openNewChat).toHaveBeenCalledTimes(1);
  });
});
