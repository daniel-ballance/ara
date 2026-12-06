import { ICONS, type IconName } from './icons';

/**
 * Resolves icon markup from the entry-chunk table (`icons.ts`) or, once loaded, the lazy table
 * (`iconsLazy.ts`, which registers itself here on evaluation). Lazy chunks import `iconsLazy`
 * statically, so their icons are already registered by the time they mount; anything else (e.g. a
 * lazy icon rendered from the shell) triggers {@link loadLazyIcons} and fills in reactively.
 */
let lazyIcons = $state.raw<Readonly<Record<string, string>> | null>(null);
let pending: Promise<unknown> | null = null;

export function registerLazyIcons(table: Readonly<Record<string, string>>): void {
  lazyIcons = table;
}

/** SVG child markup for `name`, or `undefined` while the lazy table is still loading. Reactive. */
export function iconMarkup(name: IconName): string | undefined {
  return Object.hasOwn(ICONS, name) ? ICONS[name as keyof typeof ICONS] : lazyIcons?.[name];
}

/** Fetch the lazy icon table once (retried on the next call if the chunk fails to load). */
export function loadLazyIcons(): Promise<unknown> {
  pending ??= import('./iconsLazy').catch((err: unknown) => {
    pending = null;
    throw err;
  });
  return pending;
}
