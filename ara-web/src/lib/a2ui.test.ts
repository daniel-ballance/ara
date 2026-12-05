import { describe, expect, it } from 'vitest';
import {
  BASIC_CATALOG_ID,
  MAX_ARRAY_INDEX,
  applyA2UIOperations,
  evaluateChecks,
  isSafeCatalogRegex,
  isSurfaceWithinBudget,
  resolveButtonAction,
  resolveDynamicString,
  resolveDynamicValue,
  safeHref,
  setJsonPointer,
} from './a2ui';
import { A2UI_ICON_MAP, ICONS, resolveA2UIIconName } from './icons';

describe('A2UI v1.0 processor & Basic Catalog evaluator', () => {
  it('applies createSurface, updateComponents, updateDataModel, and deleteSurface', () => {
    const created = applyA2UIOperations(null, 's1', [
      {
        version: '1.0',
        createSurface: {
          surfaceId: 's1',
          catalogId: BASIC_CATALOG_ID,
          components: [
            { id: 't1', component: 'Text', text: { '@path': '/user/name' } },
            { id: 'root', component: 'Card', child: 't1' },
          ],
          dataModel: { user: { name: 'Ada', count: 1 } },
        },
      },
    ]);
    expect(created.surfaceId).toBe('s1');
    expect(created.components.root.component).toBe('Card');
    expect(resolveDynamicString(created.components.t1.text, created.dataModel)).toBe('Ada');

    const updated = applyA2UIOperations(created, 's1', [
      {
        version: '1.0',
        updateDataModel: { surfaceId: 's1', path: '/user/name', value: 'Grace' },
      },
      {
        version: '1.0',
        updateDataModel: { surfaceId: 's1', path: '/user/count', value: null },
      },
      {
        version: '1.0',
        updateComponents: {
          surfaceId: 's1',
          components: [{ id: 't1', component: 'Text', text: { '@path': '/user/name' }, variant: 'caption' }],
        },
      },
    ]);
    expect(resolveDynamicString(updated.components.t1.text, updated.dataModel)).toBe('Grace');
    expect((updated.dataModel.user as Record<string, unknown>).count).toBeUndefined();
    expect(updated.components.t1.variant).toBe('caption');

    const deleted = applyA2UIOperations(updated, 's1', [
      { version: '1.0', deleteSurface: { surfaceId: 's1' } },
    ]);
    expect(deleted.deleted).toBe(true);

    // updateComponents after deleteSurface must NOT un-delete the surface.
    const stillDeleted = applyA2UIOperations(deleted, 's1', [
      {
        version: '1.0',
        updateComponents: {
          surfaceId: 's1',
          components: [{ id: 'root', component: 'Text', text: 'zombie' }],
        },
      },
    ]);
    expect(stillDeleted.deleted).toBe(true);
  });

  it('evaluates Basic Catalog v1.0 @call functions, @index offset, formatDate, nested formatString, and @checks', () => {
    const dm = {
      name: 'Ada',
      email: 'ada@example.com',
      badEmail: 'not-an-email',
      count: 3,
      price: 19.5,
      when: '2026-12-03T14:05:09',
      items: [{ title: 'Alpha' }, { title: 'Beta' }],
      structuredCheck: { valid: false },
    };

    // formatString with pointer, escaped \${, and nested function call
    expect(
      resolveDynamicValue(
        { '@call': 'formatString', args: { value: 'Hello ${/name} (\\${literal}, ${pluralize(value: /count, one: "item", other: "items")})' } },
        dm,
      ),
    ).toBe('Hello Ada (${literal}, items)');

    // formatDate honors explicit format pattern
    expect(
      resolveDynamicValue(
        { '@call': 'formatDate', args: { value: { '@path': '/when' }, format: 'yyyy-MM-dd HH:mm' } },
        dm,
      ),
    ).toBe('2026-12-03 14:05');

    expect(
      resolveDynamicValue(
        { '@call': 'pluralize', args: { value: { '@path': '/count' }, one: 'item', other: 'items' } },
        dm,
      ),
    ).toBe('items');
    expect(resolveDynamicValue({ '@call': 'email', args: { value: { '@path': '/email' } } }, dm)).toBe(true);
    expect(resolveDynamicValue({ '@call': 'email', args: { value: { '@path': '/badEmail' } } }, dm)).toBe(false);
    expect(
      resolveDynamicValue(
        {
          '@call': 'and',
          args: {
            values: [
              { '@call': 'required', args: { value: { '@path': '/name' } } },
              { '@call': 'length', args: { value: { '@path': '/name' }, min: 2, max: 10 } },
            ],
          },
        },
        dm,
      ),
    ).toBe(true);
    expect(resolveDynamicValue({ '@call': 'not', args: { value: false } }, dm)).toBe(true);

    // @index returns undefined outside template, and respects offset inside template
    expect(resolveDynamicValue({ '@call': '@index' }, dm)).toBeUndefined();
    expect(resolveDynamicValue({ '@call': '@index', args: { offset: 1 } }, dm, '/items/1', 1)).toBe(2);
    expect(resolveDynamicString({ '@path': 'title' }, dm, '/items/1', 1)).toBe('Beta');

    // @checks enforces { valid: false } objects AND failing rules without optional `message`
    const res = evaluateChecks(
      [
        { condition: { '@path': '/structuredCheck' }, message: 'Structured check failed' },
        { condition: false },
        { condition: { '@call': 'required', args: { value: { '@path': '/name' } } }, message: 'Required' },
      ],
      dm,
    );
    expect(res.valid).toBe(false);
    expect(res.errors).toEqual(['Structured check failed']);

    const silentFail = evaluateChecks([{ condition: false }], dm);
    expect(silentFail.valid).toBe(false);
    expect(silentFail.errors).toEqual([]);
  });

  it('rejects ReDoS regex patterns, unsafe URLs, prototype pollution, and oversized array indices', () => {
    expect(isSafeCatalogRegex('^[a-z0-9_-]{3,16}$')).toBe(true);
    expect(isSafeCatalogRegex('(a+)+$')).toBe(false);
    expect(isSafeCatalogRegex('(a)\\1')).toBe(false);
    expect(isSafeCatalogRegex('(?=a)a')).toBe(false);
    expect(isSafeCatalogRegex('a'.repeat(300))).toBe(false);

    expect(
      resolveDynamicValue(
        { '@call': 'regex', args: { value: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaa!', pattern: '(a+)+$' } },
        {},
      ),
    ).toBe(false);
    expect(
      resolveDynamicValue(
        { '@call': 'regex', args: { value: 'hello_1', pattern: '^[a-z0-9_]+$' } },
        {},
      ),
    ).toBe(true);

    const dm = { target: 'demo', count: 42 };
    const resolved = resolveButtonAction(
      'ara:plugins',
      'btn_1',
      {
        event: {
          name: 'disable',
          userMessage: { '@call': 'formatString', args: { value: 'Disable ${/target}' } },
          context: { name: { '@path': '/target' }, count: { '@path': '/count' } },
        },
      },
      dm,
    );
    expect(resolved?.kind).toBe('event');
    if (resolved?.kind === 'event') {
      expect(resolved.message.version).toBe('1.0');
      expect(resolved.message.action.name).toBe('disable');
      expect(resolved.message.action.surfaceId).toBe('ara:plugins');
      expect(resolved.message.action.sourceComponentId).toBe('btn_1');
      expect(resolved.message.action.context).toEqual({ name: 'demo', count: 42 });
      expect(resolved.message.action.userMessage).toBe('Disable demo');
    }

    expect(safeHref('https://a2ui.org')).toBe('https://a2ui.org/');
    expect(safeHref('javascript:alert(1)')).toBeNull();
    expect(safeHref('data:text/html,<h1>x</h1>')).toBeNull();

    // Prototype pollution blocked
    const safe = setJsonPointer({}, '/__proto__/polluted', true);
    expect(({} as Record<string, unknown>).polluted).toBeUndefined();
    expect(safe).toEqual({});

    // Array null sets slot to null without splicing, and huge indices are ignored
    const arrDel = setJsonPointer({ items: ['a', 'b', 'c'] }, '/items/1', null, '', true);
    expect(arrDel.items).toEqual(['a', null, 'c']);
    const capped = setJsonPointer({ items: [] }, `/items/${MAX_ARRAY_INDEX + 10}`, 'x');
    expect(capped.items).toEqual([]);
  });
});

it('checks each expanded surface independently of earlier renders', () => {
  const create = (size: number) => applyA2UIOperations(null, 'list', [{
    version: '1.0',
    createSurface: {
      surfaceId: 'list',
      catalogId: BASIC_CATALOG_ID,
      components: [
        { id: 'root', component: 'List', children: { componentId: 'row', path: '/items' } },
        { id: 'row', component: 'Text', text: 'row' },
      ],
      dataModel: { items: Array(size).fill('value') },
    },
  }]);
  for (let i = 0; i < 100; i++) expect(isSurfaceWithinBudget(create(100))).toBe(true);
  expect(isSurfaceWithinBudget(create(1024))).toBe(false);
  expect(isSurfaceWithinBudget(create(1023))).toBe(true);
});

it('rejects an unchecked required checkbox while keeping 0 valid', () => {
  const checks = [{ condition: { '@call': 'required', args: { value: { '@path': '/value' } } }, message: 'Required' }];
  expect(evaluateChecks(checks, { value: false }).valid).toBe(false);
  expect(evaluateChecks(checks, { value: true }).valid).toBe(true);
  expect(evaluateChecks(checks, { value: 0 }).valid).toBe(true);
});

it('rejects exponential DAG fan-out quickly and tolerates cycles', () => {
  const surface = (components: Record<string, unknown>[]) => applyA2UIOperations(null, 'dag', [{
    version: '1.0',
    createSurface: { surfaceId: 'dag', catalogId: BASIC_CATALOG_ID, components },
  }]) as Parameters<typeof isSurfaceWithinBudget>[0];
  // 2^30 expanded nodes from 31 components: must bail out at the node budget.
  const dag = Array.from({ length: 31 }, (_, i) => i === 30
    ? { id: `n${i}`, component: 'Text', text: 'leaf' }
    : { id: i === 0 ? 'root' : `n${i}`, component: 'Column', children: [`n${i + 1}`, `n${i + 1}`] });
  const started = performance.now();
  expect(isSurfaceWithinBudget(surface(dag))).toBe(false);
  expect(performance.now() - started).toBeLessThan(1000);
  const cyclic = surface([
    { id: 'root', component: 'Column', children: ['a'] },
    { id: 'a', component: 'Card', child: 'root' },
  ]);
  expect(isSurfaceWithinBudget(cyclic)).toBe(true);
});

it('maps every official A2UI v1.0 Basic Catalog icon name to a valid SVG icon', () => {
  const catalogIcons = [
    'accountCircle', 'add', 'arrowBack', 'arrowForward', 'attachFile', 'calendarToday',
    'call', 'camera', 'check', 'close', 'delete', 'download', 'edit', 'error', 'event',
    'fastForward', 'favorite', 'favoriteOff', 'folder', 'help', 'home', 'info',
    'locationOn', 'lock', 'lockOpen', 'mail', 'menu', 'moreHoriz', 'moreVert',
    'notifications', 'notificationsOff', 'pause', 'payment', 'person', 'phone', 'photo',
    'play', 'print', 'refresh', 'rewind', 'search', 'send', 'settings', 'share',
    'shoppingCart', 'skipNext', 'skipPrevious', 'star', 'starHalf', 'starOff', 'stop',
    'upload', 'visibility', 'visibilityOff', 'volumeDown', 'volumeMute', 'volumeOff',
    'volumeUp', 'warning',
  ];
  expect(Object.keys(A2UI_ICON_MAP).sort()).toEqual([...catalogIcons].sort());
  for (const name of catalogIcons) {
    const resolved = resolveA2UIIconName(name);
    expect(ICONS[resolved]).toMatch(/^<(?:path|circle|rect|line|polyline)\b/);
  }
  expect(resolveA2UIIconName('unknownIcon')).toBe('diamond');
  expect(resolveA2UIIconName('constructor')).toBe('diamond');
  expect(resolveA2UIIconName('toString')).toBe('diamond');
});
