/**
 * A cached, reactive handle around a dynamic `import()`.
 *
 * Every consumer shares one handle (declare it at module scope), so the chunk is requested at most
 * once and, once resolved, `current` is available synchronously: later mounts (and SSR renders in
 * tests after `await handle.load()`) render without an extra async hop.
 */
export interface LazyImport<T> {
  /** The resolved value, or `null` until `load()` settles. Reactive. */
  readonly current: T | null;
  /** Start (or join) the dynamic import. A failed import is retried on the next call. */
  load(): Promise<T>;
}

export function lazyImport<T>(loader: () => Promise<T>): LazyImport<T> {
  let current = $state.raw<T | null>(null);
  let pending: Promise<T> | null = null;
  return {
    get current() {
      return current;
    },
    load() {
      pending ??= loader().then(
        (value) => (current = value),
        (err: unknown) => {
          pending = null;
          throw err;
        },
      );
      return pending;
    },
  };
}
