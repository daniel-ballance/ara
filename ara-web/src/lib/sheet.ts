/**
 * Shared responsive sheet & pointer-capability helpers for mobile bottom sheets.
 *
 * Uses the same 34rem phone threshold as `.workspace-column` (`@container workspace (inline-size < 34rem)`).
 */

export const PHONE_MAX_WIDTH_REM = 34;
export const PHONE_MEDIA_QUERY = `(max-width: ${PHONE_MAX_WIDTH_REM}rem)`;
export const DESKTOP_SIDEBAR_MEDIA_QUERY = '(min-width: 60rem)';
export const COARSE_POINTER_MEDIA_QUERY = '(pointer: coarse)';
export const TOUCH_ONLY_MEDIA_QUERY = '(hover: none) and (pointer: coarse)';

export function isCoarsePointer(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return false;
  }
  return window.matchMedia(COARSE_POINTER_MEDIA_QUERY).matches;
}

export function isTouchOnly(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return false;
  }
  return window.matchMedia(TOUCH_ONLY_MEDIA_QUERY).matches;
}

export function isTouchCapable(): boolean {
  if (typeof window === 'undefined') return false;
  if (typeof window.matchMedia === 'function' && window.matchMedia(COARSE_POINTER_MEDIA_QUERY).matches) {
    return true;
  }
  return typeof navigator !== 'undefined' && (navigator.maxTouchPoints ?? 0) > 0;
}

export function isNarrowViewport(containerEl?: Element | null): boolean {
  if (typeof window === 'undefined') return false;
  if (containerEl) {
    const workspace = containerEl.closest('.workspace-column');
    if (workspace && workspace.clientWidth > 0) {
      const rootFontPx =
        parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
      return workspace.clientWidth < PHONE_MAX_WIDTH_REM * rootFontPx;
    }
  }
  if (typeof window.matchMedia === 'function') {
    return window.matchMedia(PHONE_MEDIA_QUERY).matches;
  }
  return false;
}

/**
 * Capture the currently focused HTMLElement before opening a modal/sheet so focus
 * can reliably return to the opener on close (even in browsers where button taps
 * or programmatic closes skip native focus restoration).
 */
export function captureOpener(): HTMLElement | null {
  if (typeof document === 'undefined') return null;
  const active = document.activeElement;
  if (active instanceof HTMLElement && active !== document.body && active !== document.documentElement) {
    return active;
  }
  return null;
}

/**
 * Restore focus to `opener` if focus was lost to `body` (or remained inside a closing container).
 */
export function restoreOpener(opener: HTMLElement | null, closedContainer?: HTMLElement | null): void {
  if (!opener || !opener.isConnected) return;
  const active = document.activeElement;
  const lostToBody = !active || active === document.body || active === document.documentElement;
  const stillInside = Boolean(closedContainer && active && closedContainer.contains(active));
  if (lostToBody || stillInside) {
    opener.focus({ preventScroll: true });
  }
}

/**
 * Subscribe to a CSS media query match state. Returns an unsubscribe callback.
 */
export function watchMedia(query: string, onChange: (matches: boolean) => void): () => void {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return () => {};
  }
  const mql = window.matchMedia(query);
  onChange(mql.matches);
  const listener = (event: MediaQueryListEvent) => onChange(event.matches);
  mql.addEventListener('change', listener);
  return () => mql.removeEventListener('change', listener);
}
