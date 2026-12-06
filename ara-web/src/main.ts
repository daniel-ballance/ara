import { mount } from 'svelte';
import './app.css';
import './sheet.css';
import App from './App.svelte';
import { store } from './lib/state.svelte';

const target = document.getElementById('app');
if (!target) {
  throw new Error('Missing #app root element');
}

mount(App, { target });

function readDomShellSignature(): string {
  return Array.from(
    document.querySelectorAll('script[src^="/assets/"], link[rel="stylesheet"][href^="/assets/"]'),
  )
    .map((el) => el.getAttribute('src') || el.getAttribute('href') || '')
    .filter(Boolean)
    .sort()
    .join('|');
}

function extractHtmlBuildSignature(html: string): string {
  const paths = new Set<string>();
  const re = /(?:src|href)=["'](\/assets\/[^"'#?\s<>]+\.(?:js|css))["']/gi;
  let match: RegExpExecArray | null;
  while ((match = re.exec(html)) !== null) {
    paths.add(match[1]);
  }
  return [...paths].sort().join('|');
}

if (typeof navigator !== 'undefined' && 'serviceWorker' in navigator) {
  if (import.meta.env.DEV) {
    navigator.serviceWorker
      .getRegistrations()
      .then((regs) => Promise.all(regs.map((r) => r.unregister())))
      .catch(() => {});
  } else {
    const initialSignature = readDomShellSignature();
    let registration: ServiceWorkerRegistration | null = null;
    let pendingBuildUpdate = false;
    let reloading = false;
    let wasHidden = false;
    let lastUpdateCheckAt = 0;

    const canApplyUpdateNow = () =>
      !reloading &&
      document.visibilityState === 'visible' &&
      !store.isRunning &&
      store.totalRunningCount === 0;

    const applyPendingUpdate = () => {
      if (!pendingBuildUpdate || !canApplyUpdateNow()) return;
      reloading = true;
      store.flushDrafts();
      window.location.reload();
    };

    const checkForNewBuild = async () => {
      if (!initialSignature || navigator.onLine === false) return;
      const now = Date.now();
      if (now - lastUpdateCheckAt < 5_000) return;
      lastUpdateCheckAt = now;

      void registration?.update().catch(() => {});
      try {
        const resp = await fetch('/', { cache: 'no-cache' });
        if (!resp.ok) return;
        const nextSignature = extractHtmlBuildSignature(await resp.text());
        if (nextSignature && nextSignature !== initialSignature) {
          pendingBuildUpdate = true;
          applyPendingUpdate();
        }
      } catch {
        // Offline or server temporarily unreachable; try again on next visibility return.
      }
    };

    const hadController = Boolean(navigator.serviceWorker.controller);
    navigator.serviceWorker.addEventListener('controllerchange', () => {
      if (!hadController) return;
      pendingBuildUpdate = true;
      if (wasHidden) applyPendingUpdate();
    });

    // A lazy chunk from a superseded build 404'd (the redeploy pruned it): reload once it is safe.
    window.addEventListener('vite:preloadError', () => {
      pendingBuildUpdate = true;
      applyPendingUpdate();
    });

    navigator.serviceWorker.addEventListener('message', (event) => {
      const data = event.data as { type?: unknown; assets?: unknown } | null;
      if (data?.type !== 'ARA_SHELL_UPDATED' || !Array.isArray(data.assets)) return;
      const nextSignature = data.assets
        .filter((a): a is string => typeof a === 'string' && /\.(?:js|css)$/.test(a))
        .sort()
        .join('|');
      if (initialSignature && nextSignature && nextSignature !== initialSignature) {
        pendingBuildUpdate = true;
      }
    });

    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'hidden') {
        wasHidden = true;
        return;
      }
      if (document.visibilityState === 'visible' && wasHidden) {
        wasHidden = false;
        if (pendingBuildUpdate) {
          applyPendingUpdate();
        } else {
          void checkForNewBuild();
        }
      }
    });

    window.addEventListener('load', () => {
      navigator.serviceWorker
        .register('/sw.js', { scope: '/', updateViaCache: 'none' })
        .then((reg) => {
          registration = reg;
        })
        .catch(() => {
          // Service worker registration is a progressive enhancement; ignore in restricted contexts.
        });
    });
  }
}
