import { expect, it, vi } from 'vitest';
import type { AraRequestInput } from '../src/shared/ipc';
import { PageState } from '../src/renderer/src/lib/pageState.svelte';
import { createMockAraBridge } from './testBridge';

const result = (pageRev: number, selection: string[]) => ({
  ok: true, status: 200, data: { pageState: { pageRev, data: { selection } } },
});

it('discards a reload from an old workspace while its PageState patch is still in flight', async () => {
  const pending = Promise.withResolvers<ReturnType<typeof result>>();
  const request = vi.fn(async (input: AraRequestInput) => {
    if (input.method === 'PATCH') return pending.promise;
    return input.path.includes('old') ? result(1, ['old']) : result(4, ['new']);
  });
  const page = new PageState(createMockAraBridge({ request }), vi.fn());
  await page.load('old', 'view');
  const update = page.patch({ '/selection': ['one'] });
  await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  const stale = page.load('old', 'view');
  page.reset();
  await page.load('new', 'view');
  pending.resolve(result(2, ['one']));
  await update;
  expect(await stale).toBe(false);
  expect(page.data).toEqual({ selection: ['new'] });
  expect(page.rev).toBe(4);
});

it('re-reads PageState when a patch crosses an in-flight GET', async () => {
  const pending = Promise.withResolvers<ReturnType<typeof result>>();
  const request = vi.fn(async (input: AraRequestInput) => {
    if (input.method === 'PATCH') return result(3, ['current']);
    if (request.mock.calls.length === 2) return pending.promise;
    return request.mock.calls.length === 1 ? result(1, []) : result(3, ['current']);
  });
  const page = new PageState(createMockAraBridge({ request }), vi.fn());
  await page.load('module', 'view');
  const reload = page.load('module', 'view');
  await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  await page.patch({ '/selection': ['current'] });
  pending.resolve(result(2, ['stale']));
  expect(await reload).toBe(true);
  expect(page.data).toEqual({ selection: ['current'] });
  expect(page.rev).toBe(3);
});
