export const REVEAL_STEP_EVENT = 'ara:reveal-step';

/**
 * Expand a target edit `<details class="tool-row">` (plus any enclosing collapsed work group)
 * and scroll its diff cleanly into view, respecting `prefers-reduced-motion` and re-aligning
 * once the CSS `details::details-content` transition finishes.
 */
export function revealEditStep(stepId: string, root: ParentNode = document): boolean {
  if (typeof document === 'undefined' || typeof window === 'undefined') return false;
  const selector = `[data-step-id="${CSS.escape(stepId)}"]`;
  const target = root.querySelector<HTMLElement>(selector);
  if (!target) return false;

  const parentWork = target.closest('details.work-details');
  if (parentWork instanceof HTMLDetailsElement && !parentWork.open) {
    parentWork.open = true;
  }
  if (target instanceof HTMLDetailsElement) {
    target.dispatchEvent(new CustomEvent(REVEAL_STEP_EVENT));
    target.open = true;
  }

  const reducedMotion =
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const behavior: ScrollBehavior = reducedMotion ? 'auto' : 'smooth';

  let cancelled = false;
  let settleTimer: number | null = null;
  const cleanup = () => {
    if (settleTimer !== null) {
      window.clearTimeout(settleTimer);
      settleTimer = null;
    }
    window.removeEventListener('wheel', cancel);
    window.removeEventListener('touchstart', cancel);
    window.removeEventListener('pointerdown', cancel);
  };
  const cancel = () => {
    cancelled = true;
    cleanup();
  };
  window.addEventListener('wheel', cancel, { passive: true, once: true });
  window.addEventListener('touchstart', cancel, { passive: true, once: true });
  window.addEventListener('pointerdown', cancel, { passive: true, once: true });

  requestAnimationFrame(() => {
    if (cancelled || !target.isConnected) {
      cleanup();
      return;
    }
    target.scrollIntoView({ behavior, block: 'start' });

    const settleMs = reducedMotion ? 110 : 240;
    settleTimer = window.setTimeout(() => {
      if (!cancelled && target.isConnected) {
        const diffEl = target.querySelector<HTMLElement>('.diff-card') ?? target;
        const viewport = target.closest<HTMLElement>('.timeline-viewport');
        if (viewport) {
          const vpRect = viewport.getBoundingClientRect();
          const targetRect = target.getBoundingClientRect();
          const diffRect = diffEl.getBoundingClientRect();
          if (diffRect.bottom > vpRect.bottom || targetRect.top < vpRect.top) {
            target.scrollIntoView({ behavior, block: 'start' });
          }
        } else {
          target.scrollIntoView({ behavior, block: 'start' });
        }
      }
      cleanup();
    }, settleMs);
  });

  return true;
}
