import { isTouchCapable } from './sheet';

export function watchVisualViewport(
  getWorkspaceBody: () => HTMLElement | undefined,
  update: (pinned: boolean, keyboard: boolean, height: string | null, top: string | null) => void,
  syncTimelineScroll: () => void,
): () => void {
  const root = document.documentElement;
  const resetWorkspaceScroll = () => {
    const workspace = getWorkspaceBody();
    if (workspace && workspace.scrollTop !== 0) workspace.scrollTop = 0;
  };
  const vv = window.visualViewport;
  let vvRaf: number | null = null;
  let settleTimers: number[] = [];
  let wasPinned = false;
  // Track resting viewport height per width so iOS Safari shrinking both innerHeight and
  // clientHeight alongside visualViewport (e.g. closed landscape with position:fixed shell)
  // still detects the on-screen keyboard reliably.
  let baselineWidth = Math.round(vv?.width ?? window.innerWidth);
  let baselineHeight = Math.max(window.innerHeight, root.clientHeight, Math.round(vv?.height ?? 0));

  const clearSettleTimers = () => {
    for (const id of settleTimers) window.clearTimeout(id);
    settleTimers = [];
  };

  const resetOuterScroll = () => {
    if (window.scrollY !== 0 || window.scrollX !== 0) {
      window.scrollTo(0, 0);
    }
    if (root.scrollTop !== 0) root.scrollTop = 0;
    if (document.body && document.body.scrollTop !== 0) document.body.scrollTop = 0;
    resetWorkspaceScroll();
  };

  const isEditableFocused = () => {
    const el = document.activeElement;
    if (!el) return false;
    const tag = el.tagName;
    return tag === 'TEXTAREA' || tag === 'INPUT' || (el as HTMLElement).isContentEditable;
  };

  const isComposerFocused = () => document.activeElement?.id === 'ara-prompt-input';

  const syncViewport = () => {
    vvRaf = null;
    const touch = isTouchCapable();
    const editable = isEditableFocused();
    if (!vv) {
      const kb = touch && isComposerFocused() && window.innerHeight < 540;
      update(false, kb, null, null);
      root.dataset.vvPinned = 'false';
      root.dataset.keyboardOpen = String(kb);
      root.dataset.vvCramped = 'false';
      root.style.removeProperty('--vv-height');
      root.style.removeProperty('--vv-top');
      if (wasPinned) {
        wasPinned = false;
        resetOuterScroll();
      }
      return;
    }

    const unzoomed = Math.abs(vv.scale - 1) < 0.05;
    const curWidth = Math.round(vv.width);
    const curMeasuredHeight = Math.max(window.innerHeight, root.clientHeight, Math.round(vv.height));
    if (Math.abs(curWidth - baselineWidth) > 16) {
      // Orientation or fold changed: reset baseline to the new pose's height.
      baselineWidth = curWidth;
      baselineHeight = curMeasuredHeight;
    } else if (!editable && unzoomed) {
      // Resting state (no input focused): keep baseline synced with Safari's toolbar height.
      baselineHeight = curMeasuredHeight;
    } else if (curMeasuredHeight > baselineHeight) {
      baselineHeight = curMeasuredHeight;
    }

    // Recent iOS Safari can shrink both window.innerHeight and clientHeight together with
    // visualViewport when the keyboard opens; comparing against baselineHeight catches it reliably.
    const layoutHeight = Math.max(window.innerHeight, root.clientHeight, baselineHeight);
    const heightDelta = layoutHeight - vv.height;
    const softKeyboardOpen = heightDelta > 80;
    // On iPadOS, a minimized floating keyboard shortcut bar (~55-68px) can shift vv.offsetTop
    // and/or shrink vv.height by less than 80px; pin in either case so the header stays visible.
    const floatingBarShifted = vv.offsetTop > 4 || heightDelta > 40;
    const shouldPin = touch && unzoomed && editable && (softKeyboardOpen || floatingBarShifted);
    const keyboardOpen = touch && unzoomed && editable && softKeyboardOpen;
    // Only collapse .topbar when visual height is too short to fit both header (44px) and
    // compact composer (~48px) with breathing room (e.g. iPhone 17e / 18 Pro Safari landscape).
    const cramped = shouldPin && isComposerFocused() && vv.height < 115;

    if (shouldPin) {
      // If Safari shifted vv.offsetTop without shrinking vv.height (floating shortcut bar),
      // clamp the pinned height to the visible band above the bottom inset.
      const effectiveHeight =
        vv.offsetTop > 4 && vv.offsetTop + vv.height > layoutHeight + 2
          ? Math.max(120, layoutHeight - vv.offsetTop)
          : vv.height;
      const hPx = `${Math.round(effectiveHeight)}px`;
      const topPx = `${Math.round(vv.offsetTop)}px`;
      update(true, keyboardOpen, hPx, topPx);
      root.dataset.vvPinned = 'true';
      root.dataset.keyboardOpen = String(keyboardOpen);
      root.dataset.vvCramped = String(cramped);
      root.style.setProperty('--vv-height', hPx);
      root.style.setProperty('--vv-top', topPx);
      resetWorkspaceScroll();
      syncTimelineScroll();
      wasPinned = true;
    } else {
      update(false, false, null, null);
      root.dataset.vvPinned = 'false';
      root.dataset.keyboardOpen = 'false';
      root.dataset.vvCramped = 'false';
      root.style.removeProperty('--vv-height');
      root.style.removeProperty('--vv-top');
      if (wasPinned || root.scrollTop !== 0 || window.scrollY !== 0 || Boolean(getWorkspaceBody()?.scrollTop)) {
        wasPinned = false;
        resetOuterScroll();
      }
      syncTimelineScroll();
    }
  };

  const scheduleViewportSync = () => {
    if (vvRaf === null) vvRaf = requestAnimationFrame(syncViewport);
  };

  // iOS reports visualViewport changes late after focusin/focusout/orientation/fold/pageshow.
  const scheduleViewportSyncWithSettle = () => {
    scheduleViewportSync();
    clearSettleTimers();
    settleTimers.push(
      window.setTimeout(scheduleViewportSync, 120),
      window.setTimeout(scheduleViewportSync, 350),
    );
  };

  // Publish initial root attributes immediately
  syncViewport();

  vv?.addEventListener('resize', scheduleViewportSync);
  vv?.addEventListener('scroll', scheduleViewportSync);
  window.addEventListener('scroll', scheduleViewportSync, { passive: true });
  window.addEventListener('resize', scheduleViewportSyncWithSettle);
  window.addEventListener('orientationchange', scheduleViewportSyncWithSettle);
  window.addEventListener('pageshow', scheduleViewportSyncWithSettle);
  document.addEventListener('visibilitychange', scheduleViewportSyncWithSettle);
  document.addEventListener('focusin', scheduleViewportSyncWithSettle);
  document.addEventListener('focusout', scheduleViewportSyncWithSettle);

  return () => {
    if (vvRaf !== null) cancelAnimationFrame(vvRaf);
    clearSettleTimers();
    vv?.removeEventListener('resize', scheduleViewportSync);
    vv?.removeEventListener('scroll', scheduleViewportSync);
    window.removeEventListener('scroll', scheduleViewportSync);
    window.removeEventListener('resize', scheduleViewportSyncWithSettle);
    window.removeEventListener('orientationchange', scheduleViewportSyncWithSettle);
    window.removeEventListener('pageshow', scheduleViewportSyncWithSettle);
    document.removeEventListener('visibilitychange', scheduleViewportSyncWithSettle);
    document.removeEventListener('focusin', scheduleViewportSyncWithSettle);
    document.removeEventListener('focusout', scheduleViewportSyncWithSettle);
    root.style.removeProperty('--vv-height');
    root.style.removeProperty('--vv-top');
    delete root.dataset.vvPinned;
    delete root.dataset.keyboardOpen;
    delete root.dataset.vvCramped;
  };
}
