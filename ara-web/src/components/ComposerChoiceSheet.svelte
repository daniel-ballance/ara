<!--
  Lazy half of `ComposerChoiceMenu`: the reasoning-effort / permission-mode popover (bottom sheet on
  phones) and all of its open/close/focus logic. Mounted the first time its trigger is used, so the
  empty-chat cold load only pays for the trigger pill.
-->
<script lang="ts" generics="OptionValue extends string | null">
  import { attachBackdropLightDismiss, isNarrowViewport, PHONE_MEDIA_QUERY, restoreOpener, watchMedia } from '../lib/sheet';
  import Icon from './Icon.svelte';

  type FocusTarget = 'checked' | 'first' | 'last';

  interface Props {
    title: string;
    triggerEl: HTMLButtonElement | undefined;
    triggerId: string;
    menuId: string;
    titleId: string;
    closeLabel: string;
    label: string;
    value: OptionValue;
    options: readonly { value: OptionValue; label: string; description: string }[];
    permission?: boolean;
    disabled: boolean;
    open?: boolean;
    coarsePointer: boolean;
    onBeforeOpen: () => void;
    onSelect: (value: OptionValue) => Promise<unknown> | void;
  }

  let {
    title, triggerEl, triggerId, menuId, titleId, closeLabel, label, value, options,
    permission = false, disabled, open = $bindable(false), coarsePointer, onBeforeOpen, onSelect,
  }: Props = $props();
  let menuEl: HTMLDialogElement | undefined = $state();
  let groupEl: HTMLDivElement | undefined = $state();
  let busy = $state(false);
  let openViaKeyboard = false;
  let keyboardOpenTarget: FocusTarget = 'checked';

  $effect(() => watchMedia(PHONE_MEDIA_QUERY, () => closeMenu()));
  $effect(() => {
    if (menuEl) return attachBackdropLightDismiss(menuEl);
  });
  $effect(() => {
    if (disabled && isMenuOpen(menuEl)) closeMenu();
  });

  export function isOpen(): boolean {
    return isMenuOpen(menuEl);
  }

  function isMenuOpen(el: HTMLDialogElement | undefined): boolean {
    if (!el) return false;
    return el.open || el.matches(':popover-open');
  }

  export function closeMenu(restoreFocus = false) {
    if (!menuEl) return;
    if (menuEl.open) {
      menuEl.close();
    } else if (menuEl.matches(':popover-open')) {
      menuEl.hidePopover();
    }
    if (restoreFocus) {
      queueMicrotask(() => restoreOpener(triggerEl ?? null, menuEl));
    }
  }

  function optionButtons(): HTMLButtonElement[] {
    if (!groupEl) return [];
    return Array.from(
      groupEl.querySelectorAll<HTMLButtonElement>('button[role="menuitemradio"]'),
    ).filter((btn) => !btn.disabled);
  }

  /**
   * Bound an anchored non-modal popover to the visible vertical space above (or below)
   * its trigger so tall menus scroll internally instead of clipping off-screen (e.g.
   * iPhone Duo closed landscape 678x466), and position manually when CSS Anchor
   * Positioning is unsupported.
   */
  function positionAnchoredPopover() {
    if (!triggerEl || !menuEl) return;
    if (menuEl.open || isNarrowViewport()) {
      menuEl.style.top = '';
      menuEl.style.left = '';
      menuEl.style.removeProperty('--popover-max-h');
      return;
    }
    const vv = window.visualViewport;
    const vvHeight = vv ? vv.height : window.innerHeight;
    const vvTop = vv ? vv.offsetTop : 0;
    const triggerRect = triggerEl.getBoundingClientRect();
    const gap = 8;
    const margin = 8;
    const spaceAbove = triggerRect.top - vvTop - gap - margin;
    const spaceBelow = vvTop + vvHeight - triggerRect.bottom - gap - margin;
    const avail = Math.max(spaceAbove, spaceBelow);
    const maxPx = Math.max(120, Math.min(Math.floor(avail), Math.floor(vvHeight - margin * 2)));
    menuEl.style.setProperty('--popover-max-h', `${maxPx}px`);

    if (typeof CSS !== 'undefined' && CSS.supports('position-area: block-start')) return;
    const menuRect = menuEl.getBoundingClientRect();
    let top = triggerRect.top - menuRect.height - gap;
    if (top < vvTop + margin) {
      top = Math.min(vvTop + vvHeight - menuRect.height - margin, triggerRect.bottom + gap);
    }
    top = Math.max(vvTop + margin, top);
    const maxLeft = Math.max(margin, window.innerWidth - menuRect.width - margin);
    const left = Math.min(maxLeft, Math.max(margin, triggerRect.left));
    menuEl.style.top = `${Math.round(top)}px`;
    menuEl.style.left = `${Math.round(left)}px`;
  }

  export function focusItem(target: FocusTarget) {
    const items = optionButtons();
    if (items.length === 0) return;
    if (target === 'last') {
      items[items.length - 1].focus({ preventScroll: true });
      return;
    }
    if (target === 'checked') {
      const checked = items.find((btn) => btn.getAttribute('aria-checked') === 'true');
      if (checked) {
        checked.focus({ preventScroll: true });
        return;
      }
    }
    items[0].focus({ preventScroll: true });
  }

  /** Open (or close) from the trigger; keyboard opens move focus to `target` once visible. */
  export function toggle(viaKeyboard = false, target: FocusTarget = 'checked') {
    if (!menuEl) return;
    if (isMenuOpen(menuEl)) {
      closeMenu(false);
      return;
    }
    openViaKeyboard = viaKeyboard;
    keyboardOpenTarget = target;
    onBeforeOpen();
    // Sheet vs popover is determined by viewport width (<= 34rem), never by the
    // chat pane width (e.g. desktop 1440px Canvas split stays a compact popover).
    if (isNarrowViewport()) {
      menuEl.style.top = '';
      menuEl.style.left = '';
      menuEl.style.removeProperty('--popover-max-h');
      menuEl.removeAttribute('popover');
      menuEl.showModal();
      open = true;
      if (openViaKeyboard) {
        openViaKeyboard = false;
        const target = keyboardOpenTarget;
        keyboardOpenTarget = 'checked';
        queueMicrotask(() => focusItem(target));
      }
    } else {
      menuEl.setAttribute('popover', 'auto');
      positionAnchoredPopover();
      menuEl.showPopover();
    }
  }

  function handleMenuClose() {
    if (menuEl) {
      menuEl.returnValue = '';
      menuEl.style.removeProperty('--popover-max-h');
    }
    open = false;
    openViaKeyboard = false;
    queueMicrotask(() => restoreOpener(triggerEl ?? null, menuEl));
  }

  function handleMenuToggle(event: ToggleEvent) {
    const isNowOpen = event.newState === 'open';
    open = isNowOpen;
    if (isNowOpen) {
      positionAnchoredPopover();
      if (openViaKeyboard) {
        openViaKeyboard = false;
        const target = keyboardOpenTarget;
        keyboardOpenTarget = 'checked';
        queueMicrotask(() => focusItem(target));
      } else {
        // Keep focus on the non-ringed menu container on pointer/touch opens so
        // WebKit does not paint a keyboard focus ring on the first item.
        queueMicrotask(() => groupEl?.focus({ preventScroll: true }));
      }
    } else {
      menuEl?.style.removeProperty('--popover-max-h');
      openViaKeyboard = false;
      queueMicrotask(() => restoreOpener(triggerEl ?? null, menuEl));
    }
  }

  function handleMenuKeydown(event: KeyboardEvent) {
    if (event.key === 'Tab' && !menuEl?.open) {
      closeMenu(false);
      return;
    }
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      closeMenu(true);
      return;
    }
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
    const items = optionButtons();
    if (items.length === 0) return;
    const current = items.indexOf(document.activeElement as HTMLButtonElement);
    const next =
      event.key === 'Home'
        ? 0
        : event.key === 'End'
          ? items.length - 1
          : current < 0
            ? event.key === 'ArrowUp'
              ? items.length - 1
              : 0
            : (current + (event.key === 'ArrowUp' ? -1 : 1) + items.length) % items.length;
    event.preventDefault();
    items[next].focus({ preventScroll: true });
  }

  async function select(nextValue: OptionValue) {
    if (busy) return;
    busy = true;
    try {
      await onSelect(nextValue);
    } finally {
      busy = false;
      closeMenu(true);
    }
  }
</script>

<dialog
  id={menuId}
  bind:this={menuEl}
  class="effort-popover mobile-sheet" class:perm-popover={permission}
  {...{ closedby: 'any' } as Record<string, string>}
  aria-labelledby={titleId}
  ontoggle={handleMenuToggle}
  onclose={handleMenuClose}
>
  <!-- svelte-ignore a11y_autofocus -->
  <header
    class="sheet-menu-head"
    tabindex="-1"
    data-sheet-focus-root=""
    autofocus={coarsePointer ? true : undefined}
  >
    <div class="sheet-menu-title-wrap">
      <h2 id={titleId}>{title}</h2>
      <span class="sheet-current-badge" data-mode={permission ? value : undefined}>{label}</span>
    </div>
    <button
      type="button"
      class="icon-btn"
      onclick={() => closeMenu(true)}
      aria-label={closeLabel}
    >
      <Icon name="x" size={16} />
    </button>
  </header>
  <!-- svelte-ignore a11y_autofocus -->
  <div
    bind:this={groupEl}
    role="menu"
    tabindex="-1"
    data-sheet-focus-root=""
    autofocus={coarsePointer ? true : undefined}
    aria-labelledby={triggerId}
    class="effort-menu"
    onkeydown={handleMenuKeydown}
  >
    <div class="effort-menu-heading" aria-hidden="true">{title}</div>
    <div role="group" aria-label="{title}">
      {#each options as opt, idx (opt.label)}
        {#if !permission && idx === 1}
          <hr class="effort-sep" />
        {/if}
        <button
          type="button"
          role="menuitemradio"
          aria-checked={value === opt.value}
          class="effort-option"
          disabled={busy}
          onclick={() => void select(opt.value)}
        >
          <span class="effort-option-label">{opt.label}</span>
          <span class="effort-option-desc">{opt.description}</span>
        </button>
      {/each}
    </div>
  </div>
</dialog>

<style>
  .effort-popover:not(:modal) {
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface-overlay);
    color: var(--text);
    box-shadow: var(--shadow-pop);
    padding: var(--sp-1);
    min-inline-size: 13.75rem;
    max-inline-size: min(17rem, calc(100vw - 1rem));
    max-block-size: min(var(--popover-max-h, 28rem), calc(var(--vv-height, 100dvh) - 1.5rem));
    overflow-y: auto;
    overscroll-behavior-y: contain;
  }

  @supports (position-area: block-start) {
    .effort-popover:not(:modal) {
      position-anchor: --ara-effort-trigger;
      position-area: block-start span-inline-end;
      position-try-fallbacks: flip-block, flip-inline, flip-block flip-inline;
      inset: auto;
      margin: 0 0 var(--sp-2) 0;
    }
  }

  @supports not (position-area: block-start) {
    .effort-popover:not(:modal) {
      position: fixed;
      inset: auto;
      margin: 0;
    }
  }

  .sheet-menu-head {
    display: none;
  }

  .effort-popover:modal .sheet-menu-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    min-block-size: 2.75rem;
    padding: var(--sp-1) var(--sp-3) var(--sp-2) var(--sp-4);
    border-block-end: 1px solid var(--border-faint);
    flex-shrink: 0;
  }

  .sheet-menu-title-wrap {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-2);
    min-inline-size: 0;
  }

  .sheet-menu-title-wrap h2 {
    margin: 0;
    font-size: var(--text-base);
    font-weight: 600;
    color: var(--text);
  }

  .sheet-current-badge {
    display: inline-flex;
    align-items: center;
    padding: 0.125rem 0.5rem;
    border-radius: var(--r-full);
    background: var(--accent-surface);
    color: var(--accent-text);
    font-size: var(--text-xs);
    font-weight: 500;
    white-space: nowrap;
  }

  .sheet-current-badge[data-mode='read-only'] {
    background: var(--warning-surface);
    color: var(--warn-text);
  }

  .sheet-current-badge[data-mode='auto'] {
    background: var(--wash-hover);
    color: var(--text-muted);
  }

  .effort-popover:modal .effort-menu-heading {
    display: none;
  }

  .effort-popover:modal .effort-menu {
    flex: 1;
    min-block-size: 0;
    overflow-y: auto;
    overscroll-behavior-y: contain;
    padding: var(--sp-2) var(--sp-3) var(--sp-3);
  }

  .effort-popover:modal .effort-option {
    min-block-size: max(2.75rem, var(--target-size));
    padding: var(--sp-2) var(--sp-3);
    font-size: var(--text-sm);
  }

  .effort-popover:modal .effort-option-desc {
    font-size: var(--text-xs);
  }

  .effort-menu {
    display: flex;
    flex-direction: column;
    --menu-check-size: 1rem;
  }

  .effort-menu:focus {
    outline: none;
  }

  .effort-menu-heading {
    font-size: var(--text-2xs);
    font-weight: 500;
    color: var(--text-muted);
    padding: var(--sp-1) var(--sp-2) var(--sp-1);
  }

  .effort-menu [role='group'] {
    display: flex;
    flex-direction: column;
    gap: 1px;
  }

  .effort-sep {
    border: 0;
    border-block-start: 1px solid var(--border-faint);
    margin: var(--sp-1) var(--sp-1h);
  }

  .effort-option {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    inline-size: 100%;
    min-block-size: max(2rem, var(--target-size));
    padding: var(--sp-1) var(--sp-2);
    border: 0;
    border-radius: var(--r-md);
    background: transparent;
    color: var(--text);
    font-size: var(--text-xs);
    text-align: start;
    cursor: pointer;
    transition: background-color var(--dur-1) var(--ease-out);
  }

  .effort-option::before {
    content: '';
    flex: none;
    inline-size: var(--menu-check-size);
    text-align: center;
    color: var(--accent-text);
    font-weight: 600;
  }

  .effort-option[aria-checked='true']::before {
    content: '✓';
  }

  .effort-option[aria-checked='true'] {
    background: var(--accent-surface);
  }

  @media (hover: hover) {
    .effort-option:hover:not(:disabled) {
      background: var(--wash-hover);
    }

    .effort-option[aria-checked='true']:hover:not(:disabled) {
      background: var(--accent-surface);
    }
  }

  .effort-option:active:not(:disabled) {
    background: var(--wash-press);
  }

  .effort-option:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
  }

  .effort-option-label {
    font-weight: 500;
    color: var(--text);
    flex-shrink: 0;
  }

  .effort-option-desc {
    margin-inline-start: auto;
    font-size: var(--text-2xs);
    color: var(--text-muted);
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  @supports (position-area: block-start) {
    .perm-popover:not(:modal) {
      position-anchor: --ara-perm-trigger;
    }
  }

</style>
