export function isBrowserOffline(): boolean {
  return typeof navigator !== 'undefined' && navigator.onLine === false;
}

export function isPageVisible(): boolean {
  return typeof document === 'undefined' || document.visibilityState !== 'hidden';
}

export function abortableDelay(ms: number, signal: AbortSignal): Promise<void> {
  if (signal.aborted) return Promise.resolve();
  return new Promise((resolve) => {
    const onAbort = () => {
      clearTimeout(timer);
      resolve();
    };
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    signal.addEventListener('abort', onAbort, { once: true });
  });
}

interface BrowserLifecycleCallbacks {
  onHashChange(): void;
  onBeforeUnload(event: BeforeUnloadEvent): void;
  onPause(): void;
  onResume(event?: PageTransitionEvent): void;
  onOnline(): void;
  onOffline(): void;
}

export function listenForBrowserLifecycle(callbacks: BrowserLifecycleCallbacks): (() => void) | null {
  if (typeof window === 'undefined') return null;
  const browser = window;
  const page = typeof document === 'undefined' ? null : document;
  const visibility = () => {
    if (page?.visibilityState === 'hidden') callbacks.onPause();
    else callbacks.onResume();
  };
  browser.addEventListener('hashchange', callbacks.onHashChange);
  browser.addEventListener('beforeunload', callbacks.onBeforeUnload);
  page?.addEventListener('visibilitychange', visibility);
  browser.addEventListener('pagehide', callbacks.onPause);
  browser.addEventListener('pageshow', callbacks.onResume);
  browser.addEventListener('online', callbacks.onOnline);
  browser.addEventListener('offline', callbacks.onOffline);
  return () => {
    browser.removeEventListener('hashchange', callbacks.onHashChange);
    browser.removeEventListener('beforeunload', callbacks.onBeforeUnload);
    page?.removeEventListener('visibilitychange', visibility);
    browser.removeEventListener('pagehide', callbacks.onPause);
    browser.removeEventListener('pageshow', callbacks.onResume);
    browser.removeEventListener('online', callbacks.onOnline);
    browser.removeEventListener('offline', callbacks.onOffline);
  };
}
