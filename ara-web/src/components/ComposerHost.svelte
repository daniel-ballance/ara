<script module lang="ts">
  export interface ComposerEnterContext {
    key: string;
    shiftKey: boolean;
    metaKey?: boolean;
    ctrlKey?: boolean;
    altKey?: boolean;
    isComposing?: boolean;
    keyCode?: number;
    touchKeyboardPrimary: boolean;
  }

  /**
   * Decide how Enter behaves in the composer textarea.
   *
   * - Touch-keyboard-primary devices (phones, touch-only iPads, or any coarse-pointer
   *   device while the soft keyboard is open): plain Return inserts a newline so users
   *   never send half-finished messages; Cmd/Ctrl+Enter still submits (for plain
   *   Bluetooth keyboards on iPad) and the Send button submits.
   * - Hardware keyboards (desktops, laptops, and iPads with a fine-pointer trackpad/mouse
   *   such as Magic Keyboard while the soft keyboard is closed): Enter submits,
   *   Shift+Enter inserts a newline, Alt+Enter queues a follow-up.
   */
  export function decideComposerEnterAction(
    ctx: ComposerEnterContext,
  ): 'ignore' | 'newline' | 'submit-steer' | 'submit-followup' {
    if (ctx.isComposing || ctx.keyCode === 229) return 'ignore';
    if (ctx.key !== 'Enter') return 'ignore';
    if (ctx.touchKeyboardPrimary) {
      if (ctx.metaKey || ctx.ctrlKey) {
        return ctx.altKey ? 'submit-followup' : 'submit-steer';
      }
      return 'newline';
    }
    if (ctx.shiftKey) return 'newline';
    return ctx.altKey ? 'submit-followup' : 'submit-steer';
  }
</script>

<script lang="ts">
  import {
    MAX_ATTACHMENTS_PER_MESSAGE,
    buildUserWireContent,
    extractClipboardFiles,
    formatAttachmentSize,
    readFileToComposerAttachment,
    type ComposerAttachment,
  } from '../lib/attachments';
  import {
    PERMISSION_MODE_OPTIONS,
    REASONING_EFFORT_OPTIONS,
    formatEffortLabel,
    formatPermissionMode,
    formatPrettyModel,
  } from '../lib/format';
  import {
    COARSE_POINTER_MEDIA_QUERY,
    PHONE_MEDIA_QUERY,
    TOUCH_ONLY_MEDIA_QUERY,
    isCoarsePointer,
    isNarrowViewport,
    isTouchOnly,
    restoreOpener,
    watchMedia,
  } from '../lib/sheet';
  import { parseSurfaceActionPrompt } from '../lib/stores/reducer';
  import { attachBackdropLightDismiss, formatTokens } from '../lib/timeline';
  import type {
    AskUserPrompt,
    CommandSpec,
    InterruptDecision,
    InterruptPrompt,
    PermissionMode,
    QueuedPrompt,
    ReasoningEffort,
    StatusChip,
    UsageTotals,
    UserAttachmentPreview,
    UserContentPart,
  } from '../lib/types';
  import Icon from './Icon.svelte';
  import InterruptCards from './InterruptCards.svelte';

  interface Props {
    draft: string;
    isRunning: boolean;
    connected: boolean;
    modelLabel: string;
    modelDisplayName: string | null;
    reasoningEffort: ReasoningEffort | null;
    permissionMode: PermissionMode;
    commands: CommandSpec[];
    workspaceFiles: string[];
    statusChips: StatusChip[];
    usage: UsageTotals;
    contextWindow: number | null;
    interrupts: InterruptPrompt[];
    askUser: AskUserPrompt | null;
    queue?: QueuedPrompt[];
    onDraftChange: (next: string) => void;
    onSubmit: (
      text: string,
      queueMode?: 'steer' | 'followUp',
      contentParts?: UserContentPart[],
      attachments?: UserAttachmentPreview[],
    ) => void;
    onNotify?: (msg: string, tone?: 'info' | 'warning' | 'error') => void;
    onCancel: () => void;
    onOpenModelPicker: () => void;
    onSetReasoningEffort: (effort: ReasoningEffort | null) => Promise<boolean> | void;
    onCycleReasoningEffort?: () => void;
    onSetPermissionMode: (mode: PermissionMode) => Promise<boolean> | void;
    onEditQueueItem?: (entryId: string, text: string, kind?: 'steer' | 'followUp') => void;
    onRemoveQueueItem?: (entryId: string) => void;
    onWithdrawLastQueueItem?: () => void;
    onInterruptDecision: (decisions: InterruptDecision[]) => void;
    submittingRequestId?: string | null;
    onAskUserSubmit: (
      requestId: string,
      answers: Record<string, string[]>,
      customAnswers: Record<string, string>,
      cancelled: boolean,
    ) => void;
  }

  let {
    draft,
    isRunning,
    connected,
    modelLabel,
    modelDisplayName,
    reasoningEffort,
    permissionMode,
    commands,
    workspaceFiles,
    statusChips,
    usage,
    contextWindow,
    interrupts,
    askUser,
    queue = [],
    onDraftChange,
    onSubmit,
    onNotify,
    onCancel,
    onOpenModelPicker,
    onSetReasoningEffort,
    onCycleReasoningEffort,
    onSetPermissionMode,
    onEditQueueItem,
    onRemoveQueueItem,
    onWithdrawLastQueueItem,
    onInterruptDecision,
    submittingRequestId = null,
    onAskUserSubmit,
  }: Props = $props();

  const effortTriggerId = 'ara-reasoning-effort-trigger';
  const effortMenuId = 'ara-reasoning-effort-menu';
  const permTriggerId = 'ara-permission-mode-trigger';
  const permMenuId = 'ara-permission-mode-menu';

  let formEl: HTMLFormElement | undefined = $state();
  let textareaEl: HTMLTextAreaElement | undefined = $state();
  let fileInputEl: HTMLInputElement | undefined = $state();
  let effortTriggerEl: HTMLButtonElement | undefined = $state();
  let effortMenuEl: HTMLDialogElement | undefined = $state();
  let effortGroupEl: HTMLDivElement | undefined = $state();
  let permTriggerEl: HTMLButtonElement | undefined = $state();
  let permMenuEl: HTMLDialogElement | undefined = $state();
  let permGroupEl: HTMLDivElement | undefined = $state();
  let activeSlashIdx = $state(0);
  let slashDismissed = $state(false);
  let activeFileIdx = $state(0);
  let fileMentionDismissed = $state(false);
  let cursorPos = $state(0);
  let attachedFiles = $state<ComposerAttachment[]>([]);
  let isDragOver = $state(false);
  let effortOpen = $state(false);
  let effortBusy = $state(false);
  let permOpen = $state(false);
  let permBusy = $state(false);
  let coarsePointer = $state(isCoarsePointer());
  let touchOnly = $state(isTouchOnly());
  const ANY_FINE_HOVER_QUERY = '(any-pointer: fine) and (any-hover: hover)';
  let hasFineHoverPointer = $state(
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia(ANY_FINE_HOVER_QUERY).matches
      : false,
  );
  let composerFocused = $state(false);
  let mobileTrayOpen = $state(false);
  let openEffortViaKeyboard = false;
  let keyboardOpenTarget: 'checked' | 'first' | 'last' = 'checked';
  let openPermViaKeyboard = false;
  let permKeyboardTarget: 'checked' | 'first' | 'last' = 'checked';
  let caretRaf: number | null = null;
  let caretRaf2: number | null = null;

  // Coarse-pointer devices without a fine hover pointer (phones, touch-only iPads)
  // use Return for newline; desktops and iPads with Magic Keyboard/trackpad use Enter to send.
  const touchKeyboardPrimary = $derived(coarsePointer && !hasFineHoverPointer);

  const prettyModel = $derived(formatPrettyModel(modelLabel, modelDisplayName));
  const compactModel = $derived(prettyModel.replace(/\s*\([^)]*\)\s*$/, '').trim() || prettyModel);
  const effortLabel = $derived(formatEffortLabel(reasoningEffort));
  const permLabel = $derived(formatPermissionMode(permissionMode));

  $effect(() => {
    const unsubCoarse = watchMedia(COARSE_POINTER_MEDIA_QUERY, (matches) => {
      coarsePointer = matches;
    });
    const unsubTouchOnly = watchMedia(TOUCH_ONLY_MEDIA_QUERY, (matches) => {
      touchOnly = matches;
    });
    const unsubFineHover = watchMedia(ANY_FINE_HOVER_QUERY, (matches) => {
      hasFineHoverPointer = matches;
    });
    const unsubPhone = watchMedia(PHONE_MEDIA_QUERY, () => {
      closeEffortMenu(false);
      closePermMenu(false);
    });
    return () => {
      unsubCoarse();
      unsubTouchOnly();
      unsubFineHover();
      unsubPhone();
      if (caretRaf !== null) cancelAnimationFrame(caretRaf);
      if (caretRaf2 !== null) cancelAnimationFrame(caretRaf2);
    };
  });

  $effect(() => {
    if (!effortMenuEl) return;
    return attachBackdropLightDismiss(effortMenuEl);
  });

  $effect(() => {
    if (!permMenuEl) return;
    return attachBackdropLightDismiss(permMenuEl);
  });

  function isMenuOpen(el: HTMLDialogElement | undefined): boolean {
    if (!el) return false;
    return el.open || el.matches(':popover-open');
  }

  function closeEffortMenu(restoreFocus = false) {
    if (!effortMenuEl) return;
    if (effortMenuEl.open) {
      effortMenuEl.close();
    } else if (effortMenuEl.matches(':popover-open')) {
      effortMenuEl.hidePopover();
    }
    if (restoreFocus) {
      queueMicrotask(() => restoreOpener(effortTriggerEl ?? null, effortMenuEl));
    }
  }

  function closePermMenu(restoreFocus = false) {
    if (!permMenuEl) return;
    if (permMenuEl.open) {
      permMenuEl.close();
    } else if (permMenuEl.matches(':popover-open')) {
      permMenuEl.hidePopover();
    }
    if (restoreFocus) {
      queueMicrotask(() => restoreOpener(permTriggerEl ?? null, permMenuEl));
    }
  }

  $effect(() => {
    if ((isRunning || !connected) && isMenuOpen(effortMenuEl)) {
      closeEffortMenu(false);
    }
    if ((isRunning || !connected) && isMenuOpen(permMenuEl)) {
      closePermMenu(false);
    }
  });

  function effortOptionButtons(): HTMLButtonElement[] {
    if (!effortGroupEl) return [];
    return Array.from(
      effortGroupEl.querySelectorAll<HTMLButtonElement>('button[role="menuitemradio"]'),
    ).filter((btn) => !btn.disabled);
  }

  /**
   * Bound an anchored non-modal popover to the visible vertical space above (or below)
   * its trigger so tall menus scroll internally instead of clipping off-screen (e.g.
   * iPhone Duo closed landscape 678x466), and position manually when CSS Anchor
   * Positioning is unsupported.
   */
  function positionAnchoredPopover(
    triggerEl: HTMLButtonElement | undefined,
    menuEl: HTMLDialogElement | undefined,
  ) {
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

  function focusEffortItem(target: 'checked' | 'first' | 'last') {
    const items = effortOptionButtons();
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

  function toggleEffortMenu() {
    if (!effortMenuEl) return;
    if (isMenuOpen(effortMenuEl)) {
      closeEffortMenu(false);
      return;
    }
    if (isMenuOpen(permMenuEl)) {
      closePermMenu(false);
    }
    // Sheet vs popover is determined by viewport width (<= 34rem), never by the
    // chat pane width (e.g. desktop 1440px Canvas split stays a compact popover).
    if (isNarrowViewport()) {
      effortMenuEl.style.top = '';
      effortMenuEl.style.left = '';
      effortMenuEl.style.removeProperty('--popover-max-h');
      effortMenuEl.removeAttribute('popover');
      effortMenuEl.showModal();
      effortOpen = true;
      if (openEffortViaKeyboard) {
        openEffortViaKeyboard = false;
        const target = keyboardOpenTarget;
        keyboardOpenTarget = 'checked';
        queueMicrotask(() => focusEffortItem(target));
      }
    } else {
      effortMenuEl.setAttribute('popover', 'auto');
      positionAnchoredPopover(effortTriggerEl, effortMenuEl);
      effortMenuEl.showPopover();
    }
  }

  function handleEffortClose() {
    if (effortMenuEl) {
      effortMenuEl.returnValue = '';
      effortMenuEl.style.removeProperty('--popover-max-h');
    }
    effortOpen = false;
    openEffortViaKeyboard = false;
    queueMicrotask(() => restoreOpener(effortTriggerEl ?? null, effortMenuEl));
  }

  function handleEffortToggle(event: ToggleEvent) {
    const isNowOpen = event.newState === 'open';
    effortOpen = isNowOpen;
    if (isNowOpen) {
      positionAnchoredPopover(effortTriggerEl, effortMenuEl);
      if (openEffortViaKeyboard) {
        openEffortViaKeyboard = false;
        const target = keyboardOpenTarget;
        keyboardOpenTarget = 'checked';
        queueMicrotask(() => focusEffortItem(target));
      } else {
        // Keep focus on the non-ringed menu container on pointer/touch opens so
        // WebKit does not paint a keyboard focus ring on the first item.
        queueMicrotask(() => effortGroupEl?.focus({ preventScroll: true }));
      }
    } else {
      effortMenuEl?.style.removeProperty('--popover-max-h');
      openEffortViaKeyboard = false;
      queueMicrotask(() => restoreOpener(effortTriggerEl ?? null, effortMenuEl));
    }
  }

  function handleEffortTriggerPointerDown() {
    openEffortViaKeyboard = false;
  }

  function handleEffortTriggerKeydown(event: KeyboardEvent) {
    if (event.key === 'Enter' || event.key === ' ') {
      openEffortViaKeyboard = true;
      keyboardOpenTarget = 'checked';
      return;
    }
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const target = event.key === 'ArrowUp' ? 'last' : 'first';
      if (isMenuOpen(effortMenuEl)) {
        focusEffortItem(target);
      } else {
        openEffortViaKeyboard = true;
        keyboardOpenTarget = target;
        toggleEffortMenu();
      }
    }
  }

  function handleEffortMenuKeydown(event: KeyboardEvent) {
    if (event.key === 'Tab' && !effortMenuEl?.open) {
      closeEffortMenu(false);
      return;
    }
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      closeEffortMenu(true);
      return;
    }
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
    const items = effortOptionButtons();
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

  async function selectEffort(nextEffort: ReasoningEffort | null) {
    if (effortBusy) return;
    effortBusy = true;
    try {
      await onSetReasoningEffort(nextEffort);
    } finally {
      effortBusy = false;
      closeEffortMenu(true);
    }
  }

  function permOptionButtons(): HTMLButtonElement[] {
    if (!permGroupEl) return [];
    return Array.from(
      permGroupEl.querySelectorAll<HTMLButtonElement>('button[role="menuitemradio"]'),
    ).filter((btn) => !btn.disabled);
  }

  function focusPermItem(target: 'checked' | 'first' | 'last') {
    const items = permOptionButtons();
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

  function togglePermMenu() {
    if (!permMenuEl) return;
    if (isMenuOpen(permMenuEl)) {
      closePermMenu(false);
      return;
    }
    if (isMenuOpen(effortMenuEl)) {
      closeEffortMenu(false);
    }
    if (isNarrowViewport()) {
      permMenuEl.style.top = '';
      permMenuEl.style.left = '';
      permMenuEl.style.removeProperty('--popover-max-h');
      permMenuEl.removeAttribute('popover');
      permMenuEl.showModal();
      permOpen = true;
      if (openPermViaKeyboard) {
        openPermViaKeyboard = false;
        const target = permKeyboardTarget;
        permKeyboardTarget = 'checked';
        queueMicrotask(() => focusPermItem(target));
      }
    } else {
      permMenuEl.setAttribute('popover', 'auto');
      positionAnchoredPopover(permTriggerEl, permMenuEl);
      permMenuEl.showPopover();
    }
  }

  function handlePermClose() {
    if (permMenuEl) {
      permMenuEl.returnValue = '';
      permMenuEl.style.removeProperty('--popover-max-h');
    }
    permOpen = false;
    openPermViaKeyboard = false;
    queueMicrotask(() => restoreOpener(permTriggerEl ?? null, permMenuEl));
  }

  function handlePermToggle(event: ToggleEvent) {
    const isNowOpen = event.newState === 'open';
    permOpen = isNowOpen;
    if (isNowOpen) {
      positionAnchoredPopover(permTriggerEl, permMenuEl);
      if (openPermViaKeyboard) {
        openPermViaKeyboard = false;
        const target = permKeyboardTarget;
        permKeyboardTarget = 'checked';
        queueMicrotask(() => focusPermItem(target));
      } else {
        queueMicrotask(() => permGroupEl?.focus({ preventScroll: true }));
      }
    } else {
      permMenuEl?.style.removeProperty('--popover-max-h');
      openPermViaKeyboard = false;
      queueMicrotask(() => restoreOpener(permTriggerEl ?? null, permMenuEl));
    }
  }

  function handlePermTriggerPointerDown() {
    openPermViaKeyboard = false;
  }

  function handlePermTriggerKeydown(event: KeyboardEvent) {
    if (event.key === 'Enter' || event.key === ' ') {
      openPermViaKeyboard = true;
      permKeyboardTarget = 'checked';
      return;
    }
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const target = event.key === 'ArrowUp' ? 'last' : 'first';
      if (isMenuOpen(permMenuEl)) {
        focusPermItem(target);
      } else {
        openPermViaKeyboard = true;
        permKeyboardTarget = target;
        togglePermMenu();
      }
    }
  }

  function handlePermMenuKeydown(event: KeyboardEvent) {
    if (event.key === 'Tab' && !permMenuEl?.open) {
      closePermMenu(false);
      return;
    }
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      closePermMenu(true);
      return;
    }
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
    const items = permOptionButtons();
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

  async function selectPermissionMode(nextMode: PermissionMode) {
    if (permBusy) return;
    permBusy = true;
    try {
      await onSetPermissionMode(nextMode);
    } finally {
      permBusy = false;
      closePermMenu(true);
    }
  }

  // Active `@file` mention span at the current caret position
  const activeFileMention = $derived.by(() => {
    if (fileMentionDismissed || !connected || workspaceFiles.length === 0) return null;
    const pos = Math.min(cursorPos, draft.length);
    const before = draft.slice(0, pos);
    const match = before.match(/(?:^|\s)@([^\s]*)$/);
    if (!match) return null;
    const query = match[1];
    const start = pos - query.length - 1;
    return { start, end: pos, query };
  });

  const fileSuggestions = $derived.by(() => {
    if (!activeFileMention) return [];
    const q = activeFileMention.query.toLowerCase();
    if (!q) return workspaceFiles.slice(0, 8);
    const exactBase: string[] = [];
    const partial: string[] = [];
    for (const rel of workspaceFiles) {
      const low = rel.toLowerCase();
      if (!low.includes(q)) continue;
      const base = low.split('/').pop() ?? low;
      if (base.startsWith(q)) exactBase.push(rel);
      else partial.push(rel);
      if (exactBase.length + partial.length >= 24) break;
    }
    return [...exactBase, ...partial].slice(0, 8);
  });

  $effect(() => {
    if (activeFileIdx >= fileSuggestions.length) {
      activeFileIdx = 0;
    }
  });

  function keepCaretVisible(el: HTMLTextAreaElement) {
    if (el.scrollHeight <= el.clientHeight + 1) return;
    const pos = el.selectionEnd ?? el.value.length;
    if (pos >= el.value.length) {
      el.scrollTop = el.scrollHeight;
      return;
    }
    // Measure exact wrapped caret vertical offset for mid-draft edits.
    const cs = getComputedStyle(el);
    const mirror = document.createElement('div');
    mirror.style.position = 'fixed';
    mirror.style.visibility = 'hidden';
    mirror.style.pointerEvents = 'none';
    mirror.style.top = '0';
    mirror.style.left = '-9999px';
    mirror.style.boxSizing = 'border-box';
    mirror.style.width = `${el.clientWidth}px`;
    mirror.style.font = cs.font;
    mirror.style.letterSpacing = cs.letterSpacing;
    mirror.style.lineHeight = cs.lineHeight;
    mirror.style.padding = cs.padding;
    mirror.style.whiteSpace = 'pre-wrap';
    mirror.style.overflowWrap = 'break-word';
    mirror.style.wordBreak = cs.wordBreak;
    mirror.textContent = el.value.slice(0, pos);
    const marker = document.createElement('span');
    marker.textContent = '\u200b';
    mirror.appendChild(marker);
    document.body.appendChild(mirror);
    const caretTop = marker.offsetTop;
    const lineHeight = parseFloat(cs.lineHeight) || marker.offsetHeight || 20;
    mirror.remove();

    const paddingBottom = parseFloat(cs.paddingBottom) || 0;
    if (caretTop < el.scrollTop) {
      el.scrollTop = Math.max(0, caretTop);
    } else if (caretTop + lineHeight + paddingBottom > el.scrollTop + el.clientHeight) {
      el.scrollTop = Math.max(0, caretTop + lineHeight + paddingBottom - el.clientHeight);
    }
  }

  function scheduleKeepCaretVisible() {
    if (typeof requestAnimationFrame === 'undefined') return;
    if (caretRaf !== null) cancelAnimationFrame(caretRaf);
    if (caretRaf2 !== null) cancelAnimationFrame(caretRaf2);
    // Run across two animation frames: iOS Safari with `field-sizing: content`
    // can defer updating scrollHeight past the first frame after an input event.
    caretRaf = requestAnimationFrame(() => {
      caretRaf = null;
      if (textareaEl) keepCaretVisible(textareaEl);
      caretRaf2 = requestAnimationFrame(() => {
        caretRaf2 = null;
        if (textareaEl) keepCaretVisible(textareaEl);
      });
    });
  }

  $effect(() => {
    void draft;
    if (textareaEl) {
      scheduleKeepCaretVisible();
    }
  });

  function syncCursor() {
    if (!textareaEl) return;
    cursorPos = textareaEl.selectionStart ?? draft.length;
    scheduleKeepCaretVisible();
  }

  function applyFileMention(path: string) {
    if (!activeFileMention) return;
    const { start, end } = activeFileMention;
    const inserted = `@${path} `;
    const nextDraft = `${draft.slice(0, start)}${inserted}${draft.slice(end)}`;
    const nextCaret = start + inserted.length;
    fileMentionDismissed = false;
    onDraftChange(nextDraft);
    cursorPos = nextCaret;
    queueMicrotask(() => {
      if (textareaEl) {
        textareaEl.focus();
        textareaEl.setSelectionRange(nextCaret, nextCaret);
      }
    });
  }

  async function ingestFiles(files: FileList | File[]) {
    const incoming = Array.from(files);
    let skippedLimit = 0;
    for (let i = 0; i < incoming.length; i++) {
      if (attachedFiles.length >= MAX_ATTACHMENTS_PER_MESSAGE) {
        skippedLimit += incoming.length - i;
        break;
      }
      try {
        const res = await readFileToComposerAttachment(incoming[i], i);
        if (res.error) {
          onNotify?.(res.error, 'warning');
          continue;
        }
        if (res.attachment) {
          attachedFiles = [...attachedFiles, res.attachment];
        }
      } catch {
        onNotify?.(`Could not read ${incoming[i].name || 'pasted file'}`, 'warning');
      }
    }
    if (skippedLimit > 0) {
      onNotify?.(
        `Maximum of ${MAX_ATTACHMENTS_PER_MESSAGE} attachments per message reached`,
        'warning',
      );
    }
  }

  function handleClipboardPaste(event: ClipboardEvent): boolean {
    if (!connected) return false;
    const { files, suppressDefaultText } = extractClipboardFiles(event.clipboardData);
    if (files.length === 0) return false;
    if (suppressDefaultText) {
      event.preventDefault();
    }
    void ingestFiles(files);
    return true;
  }

  function handleTextareaPaste(event: ClipboardEvent) {
    handleClipboardPaste(event);
  }

  function handleFormPaste(event: ClipboardEvent) {
    if (event.target === textareaEl) return;
    handleClipboardPaste(event);
  }

  export function handleExternalPaste(event: ClipboardEvent): boolean {
    const handled = handleClipboardPaste(event);
    if (handled) {
      textareaEl?.focus();
    }
    return handled;
  }

  export function addFiles(files: FileList | File[]) {
    if (!connected || files.length === 0) return;
    void ingestFiles(files);
    textareaEl?.focus();
  }

  function handleFileInputChange(event: Event) {
    const input = event.currentTarget as HTMLInputElement;
    if (input.files && input.files.length > 0) {
      void ingestFiles(input.files);
      input.value = '';
    }
  }

  function removeAttachment(id: string) {
    attachedFiles = attachedFiles.filter((f) => f.id !== id);
  }

  function handleDragOver(event: DragEvent) {
    if (!connected) return;
    if (event.dataTransfer?.types && Array.from(event.dataTransfer.types).includes('Files')) {
      event.preventDefault();
      event.dataTransfer.dropEffect = 'copy';
      isDragOver = true;
    }
  }

  function handleDragLeave(event: DragEvent) {
    if (!formEl?.contains(event.relatedTarget as Node | null)) {
      isDragOver = false;
    }
  }

  function handleDrop(event: DragEvent) {
    isDragOver = false;
    if (!connected) return;
    if (event.dataTransfer?.files && event.dataTransfer.files.length > 0) {
      event.preventDefault();
      void ingestFiles(event.dataTransfer.files);
      textareaEl?.focus();
    }
  }

  const slashSuggestions = $derived.by(() => {
    if (slashDismissed || !draft.startsWith('/') || draft.includes(' ')) return [];
    const query = draft.slice(1).toLowerCase();
    const builtins: CommandSpec[] = [
      { name: '/new', description: 'Start a fresh thread' },
      { name: '/scratch', description: 'Start a new chat' },
      { name: '/compact', description: 'Compact thread history (/compact [focus])' },
      { name: '/export', description: 'Export thread transcript (html or jsonl)' },
      { name: '/worktree', description: 'Isolate this thread in a git worktree' },
      { name: '/fork', description: 'Fork this thread into a new branch' },
      { name: '/clear', description: 'Clear the active transcript' },
      { name: '/reload', description: 'Hot-reload core plugins and commands' },
    ];
    const all = [...commands, ...builtins];
    const seen = new Set<string>();
    return all
      .filter((c) => {
        const key = c.name.toLowerCase();
        if (seen.has(key)) return false;
        seen.add(key);
        return key.slice(1).includes(query);
      })
      .slice(0, 7);
  });

  $effect(() => {
    // Re-open slash menu whenever draft changes back to a slash prefix.
    if (draft.startsWith('/')) {
      slashDismissed = false;
    }
    if (activeSlashIdx >= slashSuggestions.length) {
      activeSlashIdx = 0;
    }
  });

  const contextMetrics = $derived.by(() => {
    if (usage.totalTokens <= 0) return null;
    const total = formatTokens(usage.totalTokens);
    const pct =
      contextWindow && usage.lastInputTokens > 0
        ? Math.min(100, Math.round((usage.lastInputTokens / contextWindow) * 100))
        : null;
    return { total, pct, warn: pct !== null && pct >= 80 };
  });

  // Collapse into a sleek single-row pill on phone-narrow panes when idle & empty,
  // while keeping a 1-tap expand toggle for model/effort/permission controls without raising the keyboard.
  const isIdlePill = $derived(
    !mobileTrayOpen &&
      !composerFocused &&
      !draft.trim() &&
      attachedFiles.length === 0 &&
      !isRunning &&
      interrupts.length === 0 &&
      !askUser &&
      queue.length === 0 &&
      !effortOpen &&
      !permOpen &&
      slashSuggestions.length === 0 &&
      fileSuggestions.length === 0 &&
      statusChips.length === 0 &&
      !contextMetrics?.warn,
  );

  const hasCustomMobileOptions = $derived(
    reasoningEffort !== null || permissionMode !== 'auto',
  );

  export function focusInput() {
    textareaEl?.focus();
  }

  export function closeSlashMenu(): boolean {
    if (slashSuggestions.length > 0 && !slashDismissed) {
      slashDismissed = true;
      return true;
    }
    if (fileSuggestions.length > 0 && !fileMentionDismissed) {
      fileMentionDismissed = true;
      return true;
    }
    return false;
  }

  function applySlash(cmd: CommandSpec, executeDirectly = false) {
    slashDismissed = true;
    if (executeDirectly) {
      onDraftChange('');
      onSubmit(cmd.name);
      return;
    }
    onDraftChange(`${cmd.name} `);
    textareaEl?.focus();
  }

  function handleKeydown(event: KeyboardEvent) {
    // IME-safe check before acting on navigation or Enter.
    if (event.isComposing || event.keyCode === 229) return;

    const softKbOpen =
      typeof document !== 'undefined' && document.documentElement.dataset.keyboardOpen === 'true';
    const effectiveTouchPrimary = touchKeyboardPrimary || (coarsePointer && softKbOpen);

    if (fileSuggestions.length > 0) {
      if (event.key === 'ArrowDown') {
        event.preventDefault();
        activeFileIdx = (activeFileIdx + 1) % fileSuggestions.length;
        return;
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault();
        activeFileIdx = (activeFileIdx - 1 + fileSuggestions.length) % fileSuggestions.length;
        return;
      }
      if (event.key === 'Tab' || (event.key === 'Enter' && !event.shiftKey && !effectiveTouchPrimary)) {
        event.preventDefault();
        const picked = fileSuggestions[activeFileIdx];
        if (picked) applyFileMention(picked);
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        fileMentionDismissed = true;
        return;
      }
    }

    if (slashSuggestions.length > 0) {
      if (event.key === 'ArrowDown') {
        event.preventDefault();
        activeSlashIdx = (activeSlashIdx + 1) % slashSuggestions.length;
        return;
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault();
        activeSlashIdx = (activeSlashIdx - 1 + slashSuggestions.length) % slashSuggestions.length;
        return;
      }
      if (event.key === 'Tab') {
        event.preventDefault();
        const picked = slashSuggestions[activeSlashIdx];
        if (picked) applySlash(picked, false);
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        slashDismissed = true;
        return;
      }
      if (event.key === 'Enter' && !event.shiftKey && !effectiveTouchPrimary) {
        event.preventDefault();
        const picked = slashSuggestions[activeSlashIdx];
        if (picked) applySlash(picked, true);
        return;
      }
    }

    if (event.key === 'Tab' && event.shiftKey && !isRunning) {
      event.preventDefault();
      onCycleReasoningEffort?.();
      return;
    }

    if (event.key === 'ArrowUp' && event.altKey && queue.length > 0) {
      event.preventDefault();
      onWithdrawLastQueueItem?.();
      return;
    }

    const enterAction = decideComposerEnterAction({
      key: event.key,
      shiftKey: event.shiftKey,
      metaKey: event.metaKey,
      ctrlKey: event.ctrlKey,
      altKey: event.altKey,
      isComposing: event.isComposing,
      keyCode: event.keyCode,
      touchKeyboardPrimary: effectiveTouchPrimary,
    });
    if (enterAction === 'submit-steer' || enterAction === 'submit-followup') {
      event.preventDefault();
      if (draft.trim() || attachedFiles.length > 0) {
        submitComposer(enterAction === 'submit-followup' ? 'followUp' : 'steer');
      }
    }
  }

  function submitComposer(queueMode: 'steer' | 'followUp' = 'steer') {
    const text = draft.trim();
    if (!text && attachedFiles.length === 0) return;

    const { promptText, contentParts, displayAttachments } = buildUserWireContent(
      text,
      attachedFiles,
    );

    slashDismissed = false;
    fileMentionDismissed = false;
    mobileTrayOpen = false;
    attachedFiles = [];
    onDraftChange('');
    onSubmit(promptText, queueMode, contentParts, displayAttachments);
  }

  function handleSubmit(event: SubmitEvent) {
    event.preventDefault();
    submitComposer('steer');
  }
</script>

<div class="composer-inner" data-slot="composer-host">
  <InterruptCards
    {interrupts}
    {askUser}
    {isRunning}
    {composerFocused}
    {onInterruptDecision}
    {submittingRequestId}
    {onAskUserSubmit}
  />

  {#if queue.length > 0}
    <div class="queue-tray" role="region" aria-label="Queued messages">
      <div class="queue-tray-head">
        <span class="queue-tray-title">Queued ({queue.length})</span>
        <span class="queue-tray-hint">Alt+↑ recalls last · click badge to toggle Steer / Next</span>
      </div>
      <ul class="queue-list">
        {#each queue as item (item.id)}
          {@const parsedAction = parseSurfaceActionPrompt(item.text)}
          <li class="queue-row">
            <button
              type="button"
              class="queue-kind-pill"
              data-kind={item.kind}
              title={item.kind === 'steer'
                ? 'Steers mid-run at next step — click to switch to Follow-up'
                : 'Runs after current turn — click to switch to Steer'}
              onclick={() =>
                onEditQueueItem?.(
                  item.id,
                  item.text,
                  item.kind === 'steer' ? 'followUp' : 'steer',
                )}
            >
              {item.kind === 'steer' ? 'Steer' : 'Next'}
            </button>
            <span class="queue-text">
              {parsedAction ? `${parsedAction.title} · ${parsedAction.label}` : item.text}
            </span>
            <button
              type="button"
              class="icon-btn queue-rm"
              aria-label="Remove queued prompt"
              title="Remove"
              onclick={() => onRemoveQueueItem?.(item.id)}
            >
              <Icon name="x" size={12} />
            </button>
          </li>
        {/each}
      </ul>
    </div>
  {/if}

  {#if fileSuggestions.length > 0}
    <div class="slash-popover" role="listbox" aria-label="Workspace files">
      {#each fileSuggestions as relPath, idx (relPath)}
        <button
          type="button"
          role="option"
          aria-selected={idx === activeFileIdx}
          class="slash-row"
          data-active={idx === activeFileIdx}
          onmouseenter={() => {
            if (!coarsePointer) activeFileIdx = idx;
          }}
          onclick={() => applyFileMention(relPath)}
        >
          <Icon name="file-text" size={13} />
          <span class="slash-name slash-file-name">@{relPath}</span>
        </button>
      {/each}
    </div>
  {:else if slashSuggestions.length > 0}
    <div class="slash-popover" role="listbox" aria-label="Slash commands">
      {#each slashSuggestions as cmd, idx (cmd.name)}
        <button
          type="button"
          role="option"
          aria-selected={idx === activeSlashIdx}
          class="slash-row"
          data-active={idx === activeSlashIdx}
          onmouseenter={() => {
            if (!coarsePointer) activeSlashIdx = idx;
          }}
          onclick={() => applySlash(cmd, true)}
        >
          <span class="slash-name slash-cmd-name">{cmd.name}</span>
          {#if cmd.description}
            <span class="slash-desc">{cmd.description}</span>
          {/if}
        </button>
      {/each}
    </div>
  {/if}

  <form
    bind:this={formEl}
    class="composer-box"
    data-chat-composer-form=""
    data-compact-idle={isIdlePill ? 'true' : undefined}
    data-drag-over={isDragOver}
    onsubmit={handleSubmit}
    onpaste={handleFormPaste}
    ondragover={handleDragOver}
    ondragleave={handleDragLeave}
    ondrop={handleDrop}
  >
    {#if attachedFiles.length > 0}
      <div class="attachment-strip" role="region" aria-label="Attached files">
        {#each attachedFiles as file (file.id)}
          {#if file.kind === 'image' && file.previewUrl}
            <span class="attachment-pill attachment-pill-image" title="{file.name} ({formatAttachmentSize(file.size)})">
              <img
                class="attachment-thumb"
                src={file.previewUrl}
                alt={file.name}
                width="36"
                height="36"
              />
              <span class="attachment-meta">
                <span class="attachment-name">{file.name}</span>
                <span class="attachment-size">{formatAttachmentSize(file.size)}</span>
              </span>
              <button
                type="button"
                class="attachment-remove"
                aria-label="Remove {file.name}"
                onclick={() => removeAttachment(file.id)}
              >
                <Icon name="x" size={11} />
              </button>
            </span>
          {:else}
            <span class="attachment-pill" title="{file.name} ({formatAttachmentSize(file.size)})">
              <Icon name={file.kind === 'image' ? 'image' : 'file-text'} size={12} />
              <span class="attachment-name">{file.name}</span>
              <span class="attachment-size">{formatAttachmentSize(file.size)}</span>
              <button
                type="button"
                class="attachment-remove"
                aria-label="Remove {file.name}"
                onclick={() => removeAttachment(file.id)}
              >
                <Icon name="x" size={11} />
              </button>
            </span>
          {/if}
        {/each}
      </div>
    {/if}

    <input
      bind:this={fileInputEl}
      type="file"
      multiple
      hidden
      tabindex="-1"
      aria-hidden="true"
      onchange={handleFileInputChange}
    />

    <label for="ara-prompt-input" class="visually-hidden">
      Message Ara or enter a slash command
    </label>
    <textarea
      bind:this={textareaEl}
      id="ara-prompt-input"
      class="composer-textarea"
      enterkeyhint={touchKeyboardPrimary ? 'enter' : 'send'}
      value={draft}
      onfocus={() => {
        composerFocused = true;
        scheduleKeepCaretVisible();
      }}
      onblur={() => {
        composerFocused = false;
      }}
      oninput={(e) => {
        const el = e.currentTarget as HTMLTextAreaElement;
        fileMentionDismissed = false;
        cursorPos = el.selectionStart ?? el.value.length;
        onDraftChange(el.value);
        scheduleKeepCaretVisible();
      }}
      onpaste={handleTextareaPaste}
      onclick={syncCursor}
      onkeyup={syncCursor}
      onkeydown={handleKeydown}
      disabled={!connected}
      placeholder={connected ? 'Ask Ara… (/ or @)' : 'Connect to an Ara server…'}
    ></textarea>

    <div class="composer-footer">
      <div class="composer-controls-left">
        <button
          type="button"
          class="btn btn-ghost btn-sm model-pill"
          onclick={onOpenModelPicker}
          disabled={!connected || isRunning}
          title={touchOnly
            ? `${prettyModel} (${modelLabel}) · Switch model`
            : `${prettyModel} (${modelLabel}) · Switch model (⌘⇧M)`}
        >
          <span class="model-pill-text model-pill-full">{prettyModel}</span>
          <span class="model-pill-text model-pill-short" aria-hidden="true">{compactModel}</span>
          <Icon name="chevron-down" size={12} />
        </button>

        <button
          id={effortTriggerId}
          bind:this={effortTriggerEl}
          type="button"
          class="btn btn-ghost btn-sm effort-pill"
          data-custom={reasoningEffort !== null}
          aria-haspopup="menu"
          aria-expanded={effortOpen}
          aria-label="Reasoning effort: {effortLabel}"
          title="Reasoning effort: {effortLabel}"
          disabled={!connected || isRunning}
          onclick={toggleEffortMenu}
          onpointerdown={handleEffortTriggerPointerDown}
          onkeydown={handleEffortTriggerKeydown}
        >
          <Icon name="brain" size={13} />
          <span class="effort-pill-text">{effortLabel}</span>
          <span class="pill-chevron" aria-hidden="true"><Icon name="chevron-down" size={11} /></span>
        </button>
        <dialog
          id={effortMenuId}
          bind:this={effortMenuEl}
          class="effort-popover mobile-sheet"
          {...{ closedby: 'any' } as Record<string, string>}
          aria-labelledby="effort-sheet-title"
          ontoggle={handleEffortToggle}
          onclose={handleEffortClose}
        >
          <!-- svelte-ignore a11y_autofocus -->
          <header
            class="sheet-menu-head"
            tabindex="-1"
            data-sheet-focus-root=""
            autofocus={coarsePointer ? true : undefined}
          >
            <div class="sheet-menu-title-wrap">
              <h2 id="effort-sheet-title">Reasoning effort</h2>
              <span class="sheet-current-badge">{effortLabel}</span>
            </div>
            <button
              type="button"
              class="icon-btn"
              onclick={() => closeEffortMenu(true)}
              aria-label="Close reasoning effort menu"
            >
              <Icon name="x" size={16} />
            </button>
          </header>
          <!-- svelte-ignore a11y_autofocus -->
          <div
            bind:this={effortGroupEl}
            role="menu"
            tabindex="-1"
            data-sheet-focus-root=""
            autofocus={coarsePointer ? true : undefined}
            aria-labelledby={effortTriggerId}
            class="effort-menu"
            onkeydown={handleEffortMenuKeydown}
          >
            <div class="effort-menu-heading" aria-hidden="true">Reasoning effort</div>
            <div role="group" aria-label="Reasoning effort">
              {#each REASONING_EFFORT_OPTIONS as opt, idx (opt.label)}
                {#if idx === 1}
                  <hr class="effort-sep" />
                {/if}
                <button
                  type="button"
                  role="menuitemradio"
                  aria-checked={reasoningEffort === opt.value}
                  class="effort-option"
                  disabled={effortBusy}
                  onclick={() => void selectEffort(opt.value)}
                >
                  <span class="effort-option-label">{opt.label}</span>
                  <span class="effort-option-desc">{opt.description}</span>
                </button>
              {/each}
            </div>
          </div>
        </dialog>

        <button
          id={permTriggerId}
          bind:this={permTriggerEl}
          type="button"
          class="btn btn-ghost btn-sm perm-pill-btn"
          data-mode={permissionMode}
          aria-haspopup="menu"
          aria-expanded={permOpen}
          aria-label="Permission mode: {permLabel}"
          title="Permission mode: {permLabel}"
          disabled={!connected || isRunning}
          onclick={togglePermMenu}
          onpointerdown={handlePermTriggerPointerDown}
          onkeydown={handlePermTriggerKeydown}
        >
          <Icon name="shield" size={12} />
          <span class="perm-pill-text">{permLabel}</span>
          <span class="pill-chevron" aria-hidden="true"><Icon name="chevron-down" size={11} /></span>
        </button>
        <dialog
          id={permMenuId}
          bind:this={permMenuEl}
          class="effort-popover perm-popover mobile-sheet"
          {...{ closedby: 'any' } as Record<string, string>}
          aria-labelledby="perm-sheet-title"
          ontoggle={handlePermToggle}
          onclose={handlePermClose}
        >
          <!-- svelte-ignore a11y_autofocus -->
          <header
            class="sheet-menu-head"
            tabindex="-1"
            data-sheet-focus-root=""
            autofocus={coarsePointer ? true : undefined}
          >
            <div class="sheet-menu-title-wrap">
              <h2 id="perm-sheet-title">Permission mode</h2>
              <span class="sheet-current-badge" data-mode={permissionMode}>{permLabel}</span>
            </div>
            <button
              type="button"
              class="icon-btn"
              onclick={() => closePermMenu(true)}
              aria-label="Close permission mode menu"
            >
              <Icon name="x" size={16} />
            </button>
          </header>
          <!-- svelte-ignore a11y_autofocus -->
          <div
            bind:this={permGroupEl}
            role="menu"
            tabindex="-1"
            data-sheet-focus-root=""
            autofocus={coarsePointer ? true : undefined}
            aria-labelledby={permTriggerId}
            class="effort-menu"
            onkeydown={handlePermMenuKeydown}
          >
            <div class="effort-menu-heading" aria-hidden="true">Permission mode</div>
            <div role="group" aria-label="Permission mode">
              {#each PERMISSION_MODE_OPTIONS as opt (opt.value)}
                <button
                  type="button"
                  role="menuitemradio"
                  aria-checked={permissionMode === opt.value}
                  class="effort-option"
                  disabled={permBusy}
                  onclick={() => void selectPermissionMode(opt.value)}
                >
                  <span class="effort-option-label">{opt.label}</span>
                  <span class="effort-option-desc">{opt.description}</span>
                </button>
              {/each}
            </div>
          </div>
        </dialog>

        {#if contextMetrics}
          <span
            class="ctx-meter"
            data-warn={contextMetrics.warn}
            title={contextWindow
              ? `${usage.lastInputTokens.toLocaleString()} / ${contextWindow.toLocaleString()} context tokens (${usage.totalTokens.toLocaleString()} session total)`
              : `${usage.totalTokens.toLocaleString()} tokens used`}
          >
            {#if contextMetrics.pct !== null}
              <svg class="ctx-ring" width="14" height="14" viewBox="0 0 16 16" aria-hidden="true">
                <circle class="ctx-track" cx="8" cy="8" r="6" />
                <circle
                  class="ctx-fill"
                  cx="8"
                  cy="8"
                  r="6"
                  stroke-dasharray={2 * Math.PI * 6}
                  stroke-dashoffset={2 * Math.PI * 6 * (1 - contextMetrics.pct / 100)}
                />
              </svg>
              <span class="ctx-text">{contextMetrics.pct}%</span>
              <span class="ctx-tok-extra">· {contextMetrics.total}</span>
            {:else}
              <span class="ctx-text">{contextMetrics.total} tok</span>
            {/if}
          </span>
        {/if}

        {#each statusChips as chip}
          <span class="chip" data-tone={chip.tone}>{chip.label}</span>
        {/each}
      </div>

      <div class="composer-controls-right">
        <button
          type="button"
          class="compact-options-btn"
          data-custom={hasCustomMobileOptions ? 'true' : undefined}
          aria-expanded={mobileTrayOpen}
          aria-label={mobileTrayOpen
            ? 'Collapse composer options'
            : `Composer options (${compactModel}, ${effortLabel}, ${permLabel})`}
          title={mobileTrayOpen ? 'Collapse options' : `${compactModel} · ${effortLabel} · ${permLabel}`}
          onclick={() => {
            mobileTrayOpen = !mobileTrayOpen;
          }}
        >
          <span class="compact-options-label">{compactModel}</span>
          <Icon name={mobileTrayOpen ? 'chevron-down' : 'chevrons-up-down'} size={11} />
        </button>
        <button
          type="button"
          class="icon-btn attach-btn"
          onclick={() => fileInputEl?.click()}
          disabled={!connected}
          aria-label="Attach images or files"
          title={touchOnly ? 'Attach images or files' : 'Attach images or files (or paste from clipboard)'}
        >
          <Icon name="paperclip" size={15} />
        </button>
        {#if !touchKeyboardPrimary}
          <span class="enter-hint">
            {isRunning ? 'Enter steers · ⌥Enter queues' : 'Enter to send · ⇧Tab effort'}
          </span>
        {/if}
        {#if isRunning && (draft.trim() || attachedFiles.length > 0)}
          <button
            type="button"
            class="send-btn"
            data-mode="steer"
            onclick={() => submitComposer('steer')}
            aria-label="Steer running turn"
            title={touchOnly ? 'Steer running turn' : 'Steer mid-run (Enter)'}
          >
            <Icon name="zap" size={14} />
          </button>
        {/if}
        {#if isRunning}
          <button
            type="button"
            class="send-btn"
            data-mode="stop"
            onclick={onCancel}
            aria-label="Stop generation"
            title={touchOnly ? 'Stop generation' : 'Stop (Esc)'}
          >
            <Icon name="square" size={11} />
          </button>
        {:else}
          <button
            type="submit"
            class="send-btn"
            disabled={!connected || (!draft.trim() && attachedFiles.length === 0)}
            aria-label="Send message"
            title={touchOnly ? 'Send message' : 'Send (Enter)'}
          >
            <Icon name="arrow-up" size={16} />
          </button>
        {/if}
      </div>
    </div>
  </form>
</div>

<style>
  .slash-popover {
    max-block-size: min(18rem, calc(var(--vv-height, 100dvh) - 11rem));
    overflow: auto;
    overscroll-behavior-y: contain;
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface-overlay);
    box-shadow: var(--shadow-pop);
    padding: var(--sp-1);
    display: flex;
    flex-direction: column;
    gap: 1px;
  }

  /* When the virtual keyboard is open, use all available visible space above the
   * compact composer (several rows) without pushing the topbar under Safari chrome. */
  :global(:root[data-keyboard-open='true']) .slash-popover,
  :global(:root[data-vv-pinned='true']) .slash-popover,
  :global(.app-shell[data-keyboard-open='true']) .slash-popover {
    max-block-size: clamp(
      3rem,
      calc(var(--vv-height, 100dvh) - 8.5rem - env(safe-area-inset-top, 0px)),
      18rem
    );
  }

  .slash-row {
    flex-shrink: 0;
    min-inline-size: 0;
    display: flex;
    align-items: center;
    gap: var(--sp-3);
    min-block-size: var(--h-row);
    padding-inline: var(--sp-2);
    border: 0;
    border-radius: var(--r-sm);
    background: transparent;
    text-align: start;
    cursor: pointer;
  }

  .slash-row[data-active='true'] {
    background: var(--wash-hover);
  }

  @media (hover: hover) {
    .slash-row:hover {
      background: var(--wash-hover);
    }
  }

  .slash-row:active {
    background: var(--wash-press);
  }

  .slash-name {
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--accent-text);
    white-space: nowrap;
  }

  .slash-cmd-name {
    flex-shrink: 0;
  }

  .slash-file-name {
    flex: 1;
    min-inline-size: 0;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .slash-desc {
    flex: 1;
    min-inline-size: 0;
    font-size: var(--text-xs);
    color: var(--text-muted);
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .composer-box :global(.composer-textarea) {
    overflow-y: auto;
    overscroll-behavior-y: contain;
  }

  .composer-box {
    background: var(--surface-raised);
    border: 1px solid var(--border);
    border-radius: var(--r-2xl);
    padding: var(--sp-3) var(--sp-2) var(--sp-2) var(--sp-4);
    box-shadow: var(--shadow-float);
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
    transition:
      border-color var(--dur-1) var(--ease-out),
      box-shadow var(--dur-1) var(--ease-out);
  }

  .composer-box:focus-within,
  .composer-box[data-drag-over='true'] {
    border-color: var(--ring);
    box-shadow: var(--shadow-float), 0 0 0 3px var(--accent-surface);
  }

  .attachment-strip {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-1h);
    padding-inline-end: var(--sp-2);
  }

  .attachment-pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    max-inline-size: 16rem;
    padding: 3px var(--sp-1h) 3px var(--sp-2);
    border-radius: var(--r-full);
    background: var(--wash-hover);
    border: 1px solid var(--border-faint);
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text);
  }

  .attachment-pill-image {
    border-radius: var(--r-md);
    padding: 3px var(--sp-1h) 3px 3px;
  }

  .attachment-thumb {
    inline-size: 2.25rem;
    block-size: 2.25rem;
    border-radius: calc(var(--r-md) - 2px);
    object-fit: cover;
    background: var(--surface);
    flex-shrink: 0;
  }

  .attachment-meta {
    display: flex;
    flex-direction: column;
    min-inline-size: 0;
    line-height: 1.2;
  }

  .attachment-name {
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .attachment-size {
    color: var(--text-faint);
    font-size: 0.65rem;
    flex-shrink: 0;
  }

  .attachment-remove {
    display: inline-grid;
    place-items: center;
    inline-size: 1rem;
    block-size: 1rem;
    padding: 0;
    border: 0;
    border-radius: var(--r-full);
    background: transparent;
    color: var(--text-muted);
    cursor: pointer;
  }

  @media (hover: hover) {
    .attachment-remove:hover {
      background: var(--wash-press);
      color: var(--text);
    }
  }

  .attachment-remove:active {
    background: var(--wash-press);
    color: var(--text);
  }

  .composer-footer {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
  }

  .composer-controls-left {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--sp-1h);
    min-inline-size: 0;
  }

  .model-pill {
    max-inline-size: min(46vw, 19rem);
    font-family: var(--font-sans);
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--text-muted);
    padding-inline: var(--sp-2);
    margin-inline-start: calc(-1 * var(--sp-2));
  }

  @media (hover: hover) {
    .model-pill:hover:not(:disabled) {
      color: var(--text);
    }
  }

  .model-pill:active:not(:disabled),
  .effort-pill:active:not(:disabled),
  .perm-pill-btn:active:not(:disabled) {
    background: var(--wash-press);
    color: var(--text);
  }

  .model-pill-text {
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .model-pill-short {
    display: none;
  }

  .pill-chevron {
    display: inline-flex;
    align-items: center;
  }

  .effort-pill {
    anchor-name: --ara-effort-trigger;
    font-family: var(--font-sans);
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--text-muted);
    padding-inline: var(--sp-2);
    gap: 4px;
    flex-shrink: 0;
  }

  .effort-pill[data-custom='true'] {
    color: var(--accent-text);
    background: var(--accent-surface);
  }

  @media (hover: hover) {
    .effort-pill[data-custom='true']:hover:not(:disabled) {
      color: var(--accent-text);
      background: color-mix(in oklab, var(--accent) 20%, transparent);
    }
  }

  .effort-pill[aria-expanded='true'] {
    background: var(--wash-hover);
    color: var(--text);
  }

  .effort-pill[data-custom='true'][aria-expanded='true'] {
    color: var(--accent-text);
    background: color-mix(in oklab, var(--accent) 20%, transparent);
  }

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

  .perm-pill-btn {
    anchor-name: --ara-perm-trigger;
    font-family: var(--font-sans);
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--text-muted);
    padding-inline: var(--sp-2);
    gap: 4px;
    flex-shrink: 0;
  }

  .perm-pill-btn[data-mode='read-only'] {
    color: var(--warn-text);
    background: color-mix(in oklab, var(--warn) 12%, transparent);
  }

  .perm-pill-btn[data-mode='full'] {
    color: var(--accent-text);
    background: var(--accent-surface);
  }

  @media (hover: hover) {
    .perm-pill-btn[data-mode='read-only']:hover:not(:disabled) {
      color: var(--warn-text);
      background: color-mix(in oklab, var(--warn) 20%, transparent);
    }

    .perm-pill-btn[data-mode='full']:hover:not(:disabled) {
      color: var(--accent-text);
      background: color-mix(in oklab, var(--accent) 20%, transparent);
    }
  }

  .perm-pill-btn[aria-expanded='true'] {
    background: var(--wash-hover);
    color: var(--text);
  }

  @supports (position-area: block-start) {
    .perm-popover:not(:modal) {
      position-anchor: --ara-perm-trigger;
    }
  }

  .ctx-meter {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .ctx-meter[data-warn='true'] {
    color: var(--warn-text);
  }

  .ctx-ring {
    transform: rotate(-90deg);
    flex-shrink: 0;
  }

  .ctx-track {
    fill: none;
    stroke: var(--border);
    stroke-width: 2;
  }

  .ctx-fill {
    fill: none;
    stroke: currentColor;
    stroke-width: 2;
    stroke-linecap: round;
  }

  .composer-controls-right {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    flex-shrink: 0;
  }

  .compact-options-btn {
    display: none;
    align-items: center;
    gap: 3px;
    max-inline-size: 6.25rem;
    min-inline-size: 0;
    block-size: 2rem;
    min-block-size: 2rem;
    padding-inline: 0.45rem;
    border: 1px solid var(--border-faint);
    border-radius: var(--r-full);
    background: var(--surface);
    color: var(--text-muted);
    font-size: var(--text-2xs);
    font-weight: 500;
    cursor: pointer;
    flex-shrink: 0;
    transition:
      background-color var(--dur-1) var(--ease-out),
      border-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  .compact-options-btn[data-custom='true'] {
    border-color: var(--accent-border);
    background: var(--accent-surface);
    color: var(--accent-text);
  }

  .compact-options-btn:active {
    background: var(--wash-press);
    color: var(--text);
  }

  .compact-options-label {
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .enter-hint {
    font-size: var(--text-2xs);
    color: var(--text-faint);
  }

  @container workspace (inline-size < 36rem) {
    .enter-hint,
    .ctx-tok-extra {
      display: none;
    }
  }

  @media (hover: none) and (pointer: coarse) {
    .enter-hint,
    .queue-tray-hint {
      display: none;
    }
  }

  .send-btn {
    inline-size: max(2rem, var(--target-size));
    block-size: max(2rem, var(--target-size));
    border: 0;
    border-radius: var(--r-full);
    display: inline-grid;
    place-items: center;
    background: var(--accent);
    color: var(--accent-ink);
    cursor: pointer;
    transition:
      background-color var(--dur-1) var(--ease-out),
      scale var(--dur-1) var(--ease-out);
  }

  @media (hover: hover) {
    .send-btn:hover:not(:disabled) {
      background: color-mix(in oklab, var(--accent) 88%, var(--ink));
    }
  }

  .send-btn:active:not(:disabled) {
    scale: 0.94;
  }

  .send-btn:disabled {
    background: var(--wash-press);
    color: var(--text-faint);
    cursor: default;
  }

  .send-btn[data-mode='stop'] {
    background: var(--ink);
    color: var(--canvas);
  }

  .send-btn[data-mode='steer'] {
    background: color-mix(in oklab, var(--warn) 20%, transparent);
    color: var(--warn-text);
  }

  .queue-tray {
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface);
    padding: var(--sp-1h) var(--sp-2h);
    margin-bottom: var(--sp-1h);
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
  }

  .queue-tray-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .queue-tray-title {
    font-weight: 600;
    color: var(--text);
  }

  .queue-tray-hint {
    color: var(--text-faint);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .queue-list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 3px;
  }

  .queue-row {
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    font-size: var(--text-xs);
  }

  .queue-kind-pill {
    border: 1px solid var(--border-faint);
    border-radius: var(--r-full);
    padding: 0.05rem 0.45rem;
    font-size: 0.65rem;
    font-weight: 600;
    background: var(--wash-hover);
    color: var(--text-muted);
    cursor: pointer;
    flex-shrink: 0;
  }

  .queue-kind-pill:active {
    background: var(--wash-press);
  }

  .queue-kind-pill[data-kind='steer'] {
    background: var(--warning-surface);
    border-color: color-mix(in oklab, var(--warn) 35%, transparent);
    color: var(--warn-text);
  }

  .queue-text {
    flex: 1;
    min-inline-size: 0;
    color: var(--text);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .queue-rm {
    inline-size: 1.35rem;
    block-size: 1.35rem;
    flex-shrink: 0;
  }

  @container workspace (inline-size < 34rem) {
    .composer-box {
      border-radius: 1.25rem;
      padding: 0.45rem 0.45rem 0.35rem 0.75rem;
      gap: 0.2rem;
    }

    .composer-box :global(.composer-textarea) {
      min-block-size: 1lh;
      max-block-size: 5lh;
      line-height: 1.4;
    }

    .composer-footer {
      gap: 4px;
    }

    .composer-controls-left {
      flex-wrap: nowrap;
      gap: 2px;
      overflow: visible;
    }

    .model-pill {
      max-inline-size: 9rem;
      min-inline-size: 0;
      min-block-size: 2rem;
      block-size: 2rem;
      padding-inline: 0.4rem;
      margin-inline-start: -0.4rem;
    }

    .model-pill-full {
      display: none;
    }

    .model-pill-short {
      display: inline;
    }

    .effort-pill,
    .perm-pill-btn {
      min-inline-size: 2rem;
      min-block-size: 2rem;
      block-size: 2rem;
      padding-inline: 0.35rem;
      gap: 3px;
    }

    .effort-pill .pill-chevron,
    .perm-pill-btn .pill-chevron {
      display: none;
    }

    .composer-controls-right {
      gap: 4px;
    }

    .attach-btn,
    .send-btn {
      min-inline-size: 2rem;
      min-block-size: 2rem;
      inline-size: 2rem;
      block-size: 2rem;
    }

    /* Single-line mobile idle pill (~46px tall) to maximize vertical reading area. */
    .composer-box[data-compact-idle='true'] {
      flex-direction: row;
      align-items: center;
      border-radius: var(--r-full);
      padding: 0.35rem 0.4rem;
      gap: 0.25rem;
    }

    .composer-box[data-compact-idle='true'] .composer-footer,
    .composer-box[data-compact-idle='true'] .composer-controls-right {
      display: contents;
    }

    .composer-box[data-compact-idle='true'] .composer-controls-left {
      display: none;
    }

    .composer-box[data-compact-idle='true'] .attach-btn {
      order: 1;
      flex-shrink: 0;
    }

    .composer-box[data-compact-idle='true'] :global(.composer-textarea) {
      order: 2;
      flex: 1 1 0;
      width: 100%;
      height: auto;
      min-inline-size: 0;
      min-block-size: 1lh;
      max-block-size: 1lh;
      padding-block: 0.15rem;
      padding-inline: 0.2rem;
      line-height: 1.4;
      overflow: hidden;
    }

    .composer-box[data-compact-idle='true'] .compact-options-btn {
      display: inline-flex;
      order: 3;
    }

    .composer-box[data-compact-idle='true'] .send-btn {
      order: 4;
      flex-shrink: 0;
    }

    /* When user explicitly expanded the tray on mobile, offer a compact collapse chevron. */
    .composer-box:not([data-compact-idle='true']) .compact-options-btn[aria-expanded='true'] {
      display: inline-grid;
      place-items: center;
      inline-size: 2rem;
      padding-inline: 0;
      border-color: transparent;
      background: transparent;
    }

    .composer-box:not([data-compact-idle='true']) .compact-options-btn[aria-expanded='true'] .compact-options-label {
      display: none;
    }
  }

  /* On ultra-narrow phones (e.g. Duo folded 382px), keep the idle model pill extra trim. */
  @container workspace (inline-size < 25rem) {
    .composer-box[data-compact-idle='true'] .compact-options-btn {
      max-inline-size: 5rem;
      padding-inline: 0.35rem;
    }
  }

  /* Only drop default effort/permission text labels on phone-narrow panes, keeping
   * labels readable on desktop split-view panes (~510px / 31.875rem). */
  @container workspace (inline-size < 28rem) {
    .effort-pill:not([data-custom='true']) .effort-pill-text,
    .perm-pill-btn[data-mode='auto'] .perm-pill-text {
      display: none;
    }
  }

  /* Expand hit area to 44pt on coarse pointers while keeping compact visual pills. */
  @media (pointer: coarse) {
    .model-pill,
    .effort-pill,
    .perm-pill-btn,
    .compact-options-btn,
    .attach-btn,
    .send-btn,
    .attachment-remove,
    .queue-rm {
      position: relative;
    }

    .model-pill::after,
    .effort-pill::after,
    .perm-pill-btn::after,
    .compact-options-btn::after,
    .attach-btn::after,
    .send-btn::after {
      content: '';
      position: absolute;
      inset-block: -6px;
      inset-inline: -3px;
    }

    .attachment-remove::after,
    .queue-rm::after {
      content: '';
      position: absolute;
      inset: -12px;
    }
  }

  /* Collapse into a compact single-row pill whenever the on-screen keyboard is open
   * (portrait phones, landscape phones, and unfolded Duo 951x669 alike), preserving
   * several lines of transcript above the composer. */
  :global(:root[data-keyboard-open='true']) .composer-box:not(:has(.attachment-strip)),
  :global(.app-shell[data-keyboard-open='true']) .composer-box:not(:has(.attachment-strip)) {
    flex-direction: row;
    align-items: flex-end;
    border-radius: 1.25rem;
    padding: 0.25rem 0.35rem 0.25rem 0.75rem;
    gap: 0.35rem;
  }

  :global(:root[data-keyboard-open='true']) .composer-box:not(:has(.attachment-strip)) :global(.composer-textarea),
  :global(.app-shell[data-keyboard-open='true']) .composer-box:not(:has(.attachment-strip)) :global(.composer-textarea) {
    flex: 1;
    min-inline-size: 0;
    min-block-size: 1lh;
    /* Whole lines plus the block padding, so no line is cut off at the top or bottom. */
    max-block-size: calc(round(down, clamp(2lh, calc((var(--vv-height, 100dvh) - 9rem) * 0.28), 4lh), 1lh) + 0.3rem);
    scroll-padding-block: 0.15rem;
    line-height: 1.4;
    align-self: center;
    padding-block: 0.15rem;
  }

  :global(:root[data-keyboard-open='true']) .composer-controls-left,
  :global(.app-shell[data-keyboard-open='true']) .composer-controls-left,
  :global(:root[data-keyboard-open='true']) .enter-hint,
  :global(.app-shell[data-keyboard-open='true']) .enter-hint {
    display: none;
  }

  :global(:root[data-keyboard-open='true']) .composer-footer,
  :global(.app-shell[data-keyboard-open='true']) .composer-footer {
    flex-shrink: 0;
    gap: 4px;
  }

  :global(:root[data-keyboard-open='true']) .composer-controls-right,
  :global(.app-shell[data-keyboard-open='true']) .composer-controls-right {
    gap: 4px;
  }

  :global(:root[data-keyboard-open='true']) .attach-btn,
  :global(.app-shell[data-keyboard-open='true']) .attach-btn,
  :global(:root[data-keyboard-open='true']) .send-btn,
  :global(.app-shell[data-keyboard-open='true']) .send-btn {
    min-inline-size: 2rem;
    min-block-size: 2rem;
    inline-size: 2rem;
    block-size: 2rem;
  }

  @media (max-height: 30rem) {
    :global(:root[data-keyboard-open='true']) .composer-box:not(:has(.attachment-strip)) :global(.composer-textarea),
    :global(.app-shell[data-keyboard-open='true']) .composer-box:not(:has(.attachment-strip)) :global(.composer-textarea) {
      max-block-size: calc(2lh + 0.3rem);
    }
  }
</style>
