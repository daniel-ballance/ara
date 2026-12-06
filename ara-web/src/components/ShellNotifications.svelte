<script lang="ts">
  import { store } from '../lib/state.svelte';
  import Icon from './Icon.svelte';

  // Pointer tap / swipe-up dismissal for floating notifications
  let toastPointer: { id: number; startX: number; startY: number; kind: 'toast' | 'undo' } | null = null;
  let toastDragY = $state(0);
  let undoDragY = $state(0);

  function handleToastPointerDown(kind: 'toast' | 'undo', event: PointerEvent) {
    if (event.button !== 0 && event.pointerType === 'mouse') return;
    if ((event.target as HTMLElement | null)?.closest('button')) return;
    toastPointer = { id: event.pointerId, startX: event.clientX, startY: event.clientY, kind };
    if (kind === 'toast') store.pauseToastTimer();
    else store.pauseUndoTimer();
  }

  function handleToastPointerMove(kind: 'toast' | 'undo', event: PointerEvent) {
    if (!toastPointer || toastPointer.id !== event.pointerId || toastPointer.kind !== kind) return;
    const dy = event.clientY - toastPointer.startY;
    const offset = Math.min(0, Math.max(-48, dy));
    if (kind === 'toast') toastDragY = offset;
    else undoDragY = offset;
  }

  function handleToastPointerEnd(kind: 'toast' | 'undo', event: PointerEvent, cancelled = false) {
    if (!toastPointer || toastPointer.id !== event.pointerId || toastPointer.kind !== kind) return;
    const dx = event.clientX - toastPointer.startX;
    const dy = event.clientY - toastPointer.startY;
    toastPointer = null;
    if (kind === 'toast') toastDragY = 0;
    else undoDragY = 0;

    if (cancelled) {
      if (kind === 'toast') store.resumeToastTimer();
      else store.resumeUndoTimer();
      return;
    }

    const swipedUp = dy <= -20 && Math.abs(dy) > Math.abs(dx);
    const tapped =
      kind === 'toast' &&
      Math.hypot(dx, dy) < 6 &&
      (event.pointerType !== 'mouse' || !(window.getSelection()?.toString().length));

    if (swipedUp || tapped) {
      if (kind === 'toast') store.dismissToast();
      else store.dismissUndo();
      return;
    }

    if (kind === 'toast') store.resumeToastTimer();
    else store.resumeUndoTimer();
  }
</script>

<div class="toast-stack" role="region" aria-label="Notifications">
  {#if store.toast}
    <div
      class="toast-banner toast-dismissible"
      role="group"
      data-tone={store.toast.tone}
      style:translate={toastDragY ? `0 ${toastDragY}px` : undefined}
      onmouseenter={() => store.pauseToastTimer()}
      onmouseleave={() => store.resumeToastTimer()}
      onfocusin={() => store.pauseToastTimer()}
      onfocusout={(e) => {
        if (!(e.currentTarget as HTMLElement).contains(e.relatedTarget as Node | null)) {
          store.resumeToastTimer();
        }
      }}
      onpointerdown={(e) => handleToastPointerDown('toast', e)}
      onpointermove={(e) => handleToastPointerMove('toast', e)}
      onpointerup={(e) => handleToastPointerEnd('toast', e)}
      onpointercancel={(e) => handleToastPointerEnd('toast', e, true)}
    >
      <Icon
        name={store.toast.tone === 'error'
          ? 'circle-x'
          : store.toast.tone === 'warning'
            ? 'triangle-alert'
            : 'info'}
        size={14}
      />
      <span class="toast-message">{store.toast.text}</span>
      <button
        type="button"
        class="icon-btn toast-close"
        onclick={() => store.dismissToast()}
        aria-label="Dismiss notification"
      >
        <Icon name="x" size={13} />
      </button>
    </div>
  {/if}
  {#if store.undoDismiss}
    <div
      class="toast-banner undo-banner"
      role="group"
      data-tone="info"
      style:translate={undoDragY ? `0 ${undoDragY}px` : undefined}
      onmouseenter={() => store.pauseUndoTimer()}
      onmouseleave={() => store.resumeUndoTimer()}
      onfocusin={() => store.pauseUndoTimer()}
      onfocusout={(e) => {
        if (!(e.currentTarget as HTMLElement).contains(e.relatedTarget as Node | null)) {
          store.resumeUndoTimer();
        }
      }}
      onpointerdown={(e) => handleToastPointerDown('undo', e)}
      onpointermove={(e) => handleToastPointerMove('undo', e)}
      onpointerup={(e) => handleToastPointerEnd('undo', e)}
      onpointercancel={(e) => handleToastPointerEnd('undo', e, true)}
    >
      <Icon name="layout-dashboard" size={14} />
      <span class="toast-message">Dismissed “{store.undoDismiss.title}”</span>
      <button
        type="button"
        class="undo-action-btn"
        onclick={() => void store.restoreDismissedSurface()}
      >
        Undo
      </button>
      <button
        type="button"
        class="icon-btn toast-close"
        onclick={() => store.dismissUndo()}
        aria-label="Dismiss undo prompt"
      >
        <Icon name="x" size={13} />
      </button>
    </div>
  {/if}
</div>

<div class="visually-hidden" aria-live="polite" aria-atomic="true">
  {store.liveAnnouncement}
</div>

<style>
  .toast-stack {
    position: fixed;
    inset-inline: max(var(--sp-3), env(safe-area-inset-left, 0px))
      max(var(--sp-3), env(safe-area-inset-right, 0px));
    inset-block-start: calc(
      var(--vv-top, 0px) + env(safe-area-inset-top, 0px) + var(--h-topbar) + var(--sp-2)
    );
    inset-block-end: auto;
    z-index: 40;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: var(--sp-2);
    pointer-events: none;
  }

  @media (max-width: 59.999rem) {
    :global(:root[data-vv-cramped='true']) .toast-stack {
      inset-block-start: calc(var(--vv-top, 0px) + env(safe-area-inset-top, 0px) + var(--sp-2));
    }
  }

  @media (min-width: 60rem) {
    .toast-stack {
      inset-inline: auto max(var(--sp-4), env(safe-area-inset-right, 0px));
      inset-block-start: auto;
      inset-block-end: max(var(--sp-4), env(safe-area-inset-bottom, 0px));
      align-items: flex-end;
    }
  }

  .toast-banner {
    pointer-events: auto;
    display: inline-flex;
    align-items: center;
    gap: var(--sp-2);
    max-inline-size: min(24rem, 100%);
    padding: var(--sp-2) var(--sp-2) var(--sp-2) var(--sp-3);
    border-radius: var(--r-lg);
    border: 1px solid var(--border);
    background: var(--surface-overlay);
    color: var(--text);
    font-size: var(--text-xs);
    box-shadow: var(--shadow-pop);
    touch-action: pan-x;
  }

  .toast-banner.toast-dismissible {
    cursor: pointer;
  }

  .toast-message {
    min-inline-size: 0;
    overflow-wrap: anywhere;
  }

  @media (prefers-reduced-motion: no-preference) {
    .toast-banner {
      transition:
        opacity var(--dur-2) var(--ease-out),
        translate var(--dur-2) var(--ease-out);
    }

    @starting-style {
      .toast-banner {
        opacity: 0;
        translate: 0 -6px;
      }
    }
  }

  @media (prefers-reduced-motion: no-preference) and (min-width: 60rem) {
    @starting-style {
      .toast-banner {
        opacity: 0;
        translate: 0 6px;
      }
    }
  }

  .toast-banner[data-tone='warning'] {
    border-color: color-mix(in oklab, var(--warn) 45%, var(--border));
    color: var(--warn-text);
  }

  .toast-banner[data-tone='error'] {
    border-color: color-mix(in oklab, var(--err) 45%, var(--border));
    color: var(--err-text);
  }

  .toast-close {
    flex-shrink: 0;
  }

  .undo-action-btn {
    padding: 0.2rem 0.55rem;
    border-radius: var(--r-sm);
    border: 1px solid var(--accent-border, var(--accent));
    background: var(--accent-surface, transparent);
    color: var(--accent-text, var(--accent));
    font-size: var(--text-xs);
    font-weight: 600;
    cursor: pointer;
  }

  .undo-action-btn:active {
    background: var(--wash-press);
  }
</style>
