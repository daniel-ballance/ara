import { tick } from 'svelte';
import type { WorkbenchStore } from './state.svelte';
import type { buildTurnMeta } from './transcriptTurns';

interface ScrollOptions {
  store: WorkbenchStore;
  readonly timelineEl?: HTMLElement;
  readonly transcriptInnerEl?: HTMLElement;
  readonly hideWhileHydrating: boolean;
  readonly turnMeta: ReturnType<typeof buildTurnMeta>;
  isFollowingBottom: boolean;
  activeTurnId: string | null;
}

export function createTranscriptScroll(options: ScrollOptions) {
  const { store } = options;
  // Preserve top-visible transcript row offset when Canvas split opens/closes for scrolled-up readers
  function withScrollAnchorPreserved(fn: () => void) {
    const el = options.timelineEl;
    if (!el || options.isFollowingBottom) {
      fn();
      return;
    }
    const rows = el.querySelectorAll<HTMLElement>('[data-row-id]');
    let anchorId: string | null = null;
    let anchorOffset = 0;
    for (const rowEl of rows) {
      const top = rowEl.offsetTop - el.scrollTop;
      if (top + rowEl.offsetHeight >= 0) {
        anchorId = rowEl.dataset.rowId ?? null;
        anchorOffset = top;
        break;
      }
    }
    fn();
    if (anchorId) {
      void tick().then(() => {
        if (!options.timelineEl || options.isFollowingBottom) return;
        const target = options.timelineEl.querySelector<HTMLElement>(
          `[data-row-id="${CSS.escape(anchorId!)}"]`,
        );
        if (target) {
          options.timelineEl.scrollTop = Math.max(0, target.offsetTop - anchorOffset);
        }
      });
    }
  }

  // Smart internal follow-bottom scrolling (never forces scroll once user scrolls up).
  // Re-runs on threadId / hydration completion and uses a double-rAF so WebKit/Safari
  // reliably lands at the latest message after layout & visibility settle.
  $effect(() => {
    void store.threadId;
    const hydrating = options.hideWhileHydrating;
    const hydrated = store.activeThread.hydrated;
    const count = store.items.length;
    const last = store.items[count - 1];
    const tailLen =
      last && (last.kind === 'assistant' || last.kind === 'reasoning') ? last.text.length : 0;
    const isRunning = store.isRunning;

    if (hydrating) return;
    void hydrated; // re-run when hydration completes
    // An empty thread shows the welcome screen, which must start at its top (it can be taller than
    // a short viewport, e.g. the folded Duo in landscape), so only follow the bottom of real content.
    if (!options.isFollowingBottom || !(count > 0 || tailLen > 0 || isRunning)) return;

    let cancelled = false;
    let raf1: number | null = null;
    let raf2: number | null = null;

    const pin = () => {
      if (cancelled || !options.timelineEl || !options.isFollowingBottom) return;
      options.timelineEl.scrollTop = options.timelineEl.scrollHeight;
    };

    void tick().then(() => {
      pin();
      raf1 = requestAnimationFrame(() => {
        pin();
        raf2 = requestAnimationFrame(pin);
      });
    });

    return () => {
      cancelled = true;
      if (raf1 !== null) cancelAnimationFrame(raf1);
      if (raf2 !== null) cancelAnimationFrame(raf2);
    };
  });

  // Keep pinned to the bottom when async content (markdown, highlight.js, tables) or viewport
  // geometry changes while following bottom — without disturbing scrolled-up readers.
  $effect(() => {
    const scroller = options.timelineEl;
    const inner = options.transcriptInnerEl;
    if (!scroller || !inner || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => {
      const hasTranscript = store.items.length > 0 || store.isRunning;
      if (options.isFollowingBottom && hasTranscript && !options.hideWhileHydrating && options.timelineEl) {
        options.timelineEl.scrollTop = options.timelineEl.scrollHeight;
      }
    });
    ro.observe(inner);
    ro.observe(scroller);
    return () => ro.disconnect();
  });

  // Keep active turn synchronized for the left-edge minimap (aria-current + Safari/Firefox fallback).
  $effect(() => {
    const scroller = options.timelineEl;
    const turns = options.turnMeta.userTurns;
    // A long final answer can fill the viewport with its prompt above the observed strip.
    if (options.isFollowingBottom || !scroller || turns.length < 2 || typeof IntersectionObserver === 'undefined') {
      options.activeTurnId = turns[turns.length - 1]?.anchorId ?? null;
      return;
    }
    const visible = new Set<string>();
    const syncActive = () => {
      for (const t of turns) {
        if (visible.has(t.anchorId)) {
          options.activeTurnId = t.anchorId;
          return;
        }
      }
      // Fallback when scrolled between anchors: pick the last turn above the viewport midpoint.
      const mid = scroller.scrollTop + scroller.clientHeight * 0.35;
      let best = turns[0].anchorId;
      for (const t of turns) {
        const el = scroller.querySelector<HTMLElement>(`#${CSS.escape(t.anchorId)}`);
        if (el && el.offsetTop <= mid) best = t.anchorId;
      }
      options.activeTurnId = best;
    };
    const io = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          const id = (entry.target as HTMLElement).id;
          if (!id) continue;
          if (entry.isIntersecting) visible.add(id);
          else visible.delete(id);
        }
        syncActive();
      },
      { root: scroller, rootMargin: '-12% 0px -65% 0px', threshold: 0 },
    );
    for (const t of turns) {
      const el = scroller.querySelector<HTMLElement>(`#${CSS.escape(t.anchorId)}`);
      if (el) io.observe(el);
    }
    syncActive();
    return () => io.disconnect();
  });

  let lastTimelineClientHeight = 0;

  function handleTimelineScroll() {
    if (!options.timelineEl || options.hideWhileHydrating) return;
    // If container height changed (fold, rotation, keyboard), keep following bottom rather than
    // mistaking a shrink-induced scroll event for the user scrolling up.
    if (lastTimelineClientHeight > 0 && options.timelineEl.clientHeight !== lastTimelineClientHeight) {
      lastTimelineClientHeight = options.timelineEl.clientHeight;
      if (options.isFollowingBottom) {
        options.timelineEl.scrollTop = options.timelineEl.scrollHeight;
        return;
      }
    }
    lastTimelineClientHeight = options.timelineEl.clientHeight;
    const distanceFromBottom =
      options.timelineEl.scrollHeight - options.timelineEl.scrollTop - options.timelineEl.clientHeight;
    options.isFollowingBottom = distanceFromBottom < 48;
  }

  function jumpToLatest() {
    options.isFollowingBottom = true;
    if (options.timelineEl) {
      const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
      options.timelineEl.scrollTo({
        top: options.timelineEl.scrollHeight,
        behavior: reduced ? 'auto' : 'smooth',
      });
    }
  }

  function jumpToTurn(anchorId: string) {
    const scroller = options.timelineEl;
    if (!scroller) return;
    const target = scroller.querySelector<HTMLElement>(`#${CSS.escape(anchorId)}`);
    if (!target) return;
    options.isFollowingBottom = false;
    options.activeTurnId = anchorId;
    // Land before the next scroll event. A smooth jump starts inside the 48px
    // follow zone and can re-pin the transcript before leaving the latest turn.
    scroller.scrollTo({ top: Math.max(0, target.offsetTop - 16), behavior: 'instant' });
    target.focus({ preventScroll: true });
  }

  return { handleTimelineScroll, jumpToLatest, jumpToTurn, withScrollAnchorPreserved };
}
