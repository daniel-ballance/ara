// @vitest-environment happy-dom
import { flushSync, mount, unmount } from 'svelte';
import { SvelteMap } from 'svelte/reactivity';
import { expect, it, vi } from 'vitest';
import { BASIC_CATALOG_ID, type A2UISurfaceState } from '@ara/ui/a2ui';
import OperationalSurface from '@ara/ui/operational/surface';
import A2UICodeBlock from '../../ara-ui/src/visualizers/A2UICodeBlock.svelte';
import { ActivityStore } from '../src/renderer/src/lib/activityStore.svelte';

it('resolves accessible labels and flex weights in an operational surface', async () => {
  const surface: A2UISurfaceState = {
    surfaceId: 'form', catalogId: BASIC_CATALOG_ID, sendDataModel: false, deleted: false,
    dataModel: { dateLabel: 'Start date override' },
    components: {
      root: { id: 'root', component: 'Row', children: ['short', 'long', 'check', 'date'] },
      short: {
        id: 'short', component: 'TextField', label: 'Name', value: '', weight: 2,
        '@accessibility': { label: 'Server name' },
      },
      long: {
        id: 'long', component: 'TextField', label: 'Summary', value: '', variant: 'longText',
        accessibility: { label: 'Server summary' },
      },
      check: {
        id: 'check', component: 'CheckBox', label: 'Enabled', value: true,
        '@accessibility': { label: 'Server enabled' },
      },
      date: {
        id: 'date', component: 'DateTimeInput', enableDate: true, label: 'Start date', value: '',
        '@accessibility': { label: { '@path': '/dateLabel' } },
      },
    },
  };
  const target = document.createElement('div');
  const app = mount(OperationalSurface, { target, props: { surface, onAction: vi.fn(), onDataChange: vi.fn() } });
  try {
    flushSync();
    expect(target.querySelector('input[type=text]')?.getAttribute('aria-label')).toBe('Server name');
    expect(target.querySelector<HTMLElement>('input[type=text]')?.parentElement?.style.flexGrow).toBe('2');
    expect(target.querySelector('textarea')?.getAttribute('aria-label')).toBe('Server summary');
    expect(target.querySelector('input[type=checkbox]')?.getAttribute('aria-label')).toBe('Server enabled');
    expect(target.querySelector('input[type=date]')?.getAttribute('aria-label')).toBe('Start date override');
  } finally {
    await unmount(app);
  }
});

it('replaces highlighted code on update and copies it when the clipboard API rejects', async () => {
  const code = new SvelteMap([['text', 'const first = 1;']]);
  const onCopied = vi.fn();
  const highlighted = vi.fn(async (el: HTMLElement) => {
    const span = document.createElement('span');
    span.textContent = el.textContent;
    el.replaceChildren(span);
  });
  const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockRejectedValue(new Error('Clipboard unavailable'));
  const existing = Object.getOwnPropertyDescriptor(document, 'execCommand');
  const legacyCopy = vi.fn((command: string) => {
    expect(command).toBe('copy');
    expect(document.querySelector('textarea')?.value).toBe('const second = 2;');
    return true;
  });
  Object.defineProperty(document, 'execCommand', { configurable: true, value: legacyCopy });
  const target = document.body.appendChild(document.createElement('div'));
  const app = mount(A2UICodeBlock, {
    target, props: { get code() { return code.get('text')!; }, language: 'js', highlight: highlighted, onCopied },
  });
  try {
    flushSync();
    const first = target.querySelector('code');
    expect(first?.querySelector('span')?.textContent).toBe('const first = 1;');
    flushSync(() => code.set('text', 'const second = 2;'));
    expect(target.querySelector('code')).not.toBe(first);
    expect(target.querySelector('code span')?.textContent).toBe('const second = 2;');
    expect(highlighted).toHaveBeenCalledTimes(2);
    const button = target.querySelector<HTMLButtonElement>('button[aria-label="Copy code"]')!;
    expect(button.querySelector('svg')).toBeTruthy();
    button.focus();
    button.click();
    await vi.waitFor(() => expect(onCopied).toHaveBeenCalledWith('Copied code'));
    expect(writeText).toHaveBeenCalledWith('const second = 2;');
    expect(legacyCopy).toHaveBeenCalledOnce();
    expect(document.querySelector('textarea')).toBeNull();
    expect(document.activeElement).toBe(button);
  } finally {
    await unmount(app);
    target.remove();
    writeText.mockRestore();
    if (existing) Object.defineProperty(document, 'execCommand', existing);
    else Reflect.deleteProperty(document, 'execCommand');
  }
});

it('expires failed tile activity after twelve seconds and cancels its timers on destroy', () => {
  vi.useFakeTimers();
  const store = new ActivityStore();
  try {
    const event = {
      threadId: 'thread', instanceId: 'tile', callId: 'call', phase: 'failed' as const, tool: 'mcp:read',
      surfaceId: 'surface', pageId: 'main', actionId: 'read', actor: 'user' as const,
    };
    store.handle(event);
    vi.advanceTimersByTime(11_999);
    expect(store.forTile('tile', ['thread'])).toEqual(event);
    vi.advanceTimersByTime(1);
    expect(store.forTile('tile', ['thread'])).toBeUndefined();
    store.handle(event);
    store.destroy();
    expect(vi.getTimerCount()).toBe(0);
  } finally {
    store.destroy();
    vi.useRealTimers();
  }
});
