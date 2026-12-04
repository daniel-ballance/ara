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
  import { parseSurfaceActionPrompt } from '../lib/stores/reducer';
  import { formatTokens } from '../lib/timeline';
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
  let effortMenuEl: HTMLDivElement | undefined = $state();
  let effortGroupEl: HTMLDivElement | undefined = $state();
  let permTriggerEl: HTMLButtonElement | undefined = $state();
  let permMenuEl: HTMLDivElement | undefined = $state();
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
  let openEffortViaKeyboard = false;
  let keyboardOpenTarget: 'checked' | 'first' | 'last' = 'checked';
  let openPermViaKeyboard = false;
  let permKeyboardTarget: 'checked' | 'first' | 'last' = 'checked';

  const prettyModel = $derived(formatPrettyModel(modelLabel, modelDisplayName));
  const compactModel = $derived(prettyModel.replace(/\s*\([^)]*\)\s*$/, '').trim() || prettyModel);
  const effortLabel = $derived(formatEffortLabel(reasoningEffort));
  const permLabel = $derived(formatPermissionMode(permissionMode));

  const supportsNativeFocusgroup =
    typeof HTMLElement !== 'undefined' && 'focusGroup' in HTMLElement.prototype;

  $effect(() => {
    if (supportsNativeFocusgroup) return;
    if (effortGroupEl) effortGroupEl.setAttribute('role', 'menu');
    if (permGroupEl) permGroupEl.setAttribute('role', 'menu');
  });

  $effect(() => {
    if ((isRunning || !connected) && effortOpen && effortMenuEl?.matches(':popover-open')) {
      effortMenuEl.hidePopover();
    }
    if ((isRunning || !connected) && permOpen && permMenuEl?.matches(':popover-open')) {
      permMenuEl.hidePopover();
    }
  });

  function effortOptionButtons(): HTMLButtonElement[] {
    if (!effortGroupEl) return [];
    return Array.from(
      effortGroupEl.querySelectorAll<HTMLButtonElement>('button[role="menuitemradio"]'),
    ).filter((btn) => !btn.disabled);
  }

  function positionEffortFallback() {
    if (!effortTriggerEl || !effortMenuEl) return;
    if (typeof CSS !== 'undefined' && CSS.supports('position-area: block-start')) return;
    const triggerRect = effortTriggerEl.getBoundingClientRect();
    const menuRect = effortMenuEl.getBoundingClientRect();
    const gap = 8;
    const margin = 8;
    let top = triggerRect.top - menuRect.height - gap;
    if (top < margin) {
      top = Math.min(window.innerHeight - menuRect.height - margin, triggerRect.bottom + gap);
    }
    const maxLeft = Math.max(margin, window.innerWidth - menuRect.width - margin);
    const left = Math.min(maxLeft, Math.max(margin, triggerRect.left));
    effortMenuEl.style.top = `${Math.round(top)}px`;
    effortMenuEl.style.left = `${Math.round(left)}px`;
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

  function handleEffortToggle(event: ToggleEvent) {
    const isNowOpen = event.newState === 'open';
    effortOpen = isNowOpen;
    if (isNowOpen) {
      positionEffortFallback();
      if (openEffortViaKeyboard) {
        openEffortViaKeyboard = false;
        const target = keyboardOpenTarget;
        keyboardOpenTarget = 'checked';
        queueMicrotask(() => focusEffortItem(target));
      }
    } else {
      openEffortViaKeyboard = false;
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
      if (effortMenuEl?.matches(':popover-open')) {
        focusEffortItem(target);
      } else {
        openEffortViaKeyboard = true;
        keyboardOpenTarget = target;
        effortTriggerEl?.click();
      }
    }
  }

  function handleEffortMenuKeydown(event: KeyboardEvent) {
    if (event.key === 'Tab') {
      if (effortMenuEl?.matches(':popover-open')) effortMenuEl.hidePopover();
      return;
    }
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      if (effortMenuEl?.matches(':popover-open')) effortMenuEl.hidePopover();
      effortTriggerEl?.focus({ preventScroll: true });
      return;
    }
    if (supportsNativeFocusgroup) return;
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
            ? 0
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
      if (effortMenuEl?.matches(':popover-open')) {
        effortMenuEl.hidePopover();
      }
    }
  }

  function permOptionButtons(): HTMLButtonElement[] {
    if (!permGroupEl) return [];
    return Array.from(
      permGroupEl.querySelectorAll<HTMLButtonElement>('button[role="menuitemradio"]'),
    ).filter((btn) => !btn.disabled);
  }

  function positionPermFallback() {
    if (!permTriggerEl || !permMenuEl) return;
    if (typeof CSS !== 'undefined' && CSS.supports('position-area: block-start')) return;
    const triggerRect = permTriggerEl.getBoundingClientRect();
    const menuRect = permMenuEl.getBoundingClientRect();
    const gap = 8;
    const margin = 8;
    let top = triggerRect.top - menuRect.height - gap;
    if (top < margin) {
      top = Math.min(window.innerHeight - menuRect.height - margin, triggerRect.bottom + gap);
    }
    const maxLeft = Math.max(margin, window.innerWidth - menuRect.width - margin);
    const left = Math.min(maxLeft, Math.max(margin, triggerRect.left));
    permMenuEl.style.top = `${Math.round(top)}px`;
    permMenuEl.style.left = `${Math.round(left)}px`;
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

  function handlePermToggle(event: ToggleEvent) {
    const isNowOpen = event.newState === 'open';
    permOpen = isNowOpen;
    if (isNowOpen) {
      positionPermFallback();
      if (openPermViaKeyboard) {
        openPermViaKeyboard = false;
        const target = permKeyboardTarget;
        permKeyboardTarget = 'checked';
        queueMicrotask(() => focusPermItem(target));
      }
    } else {
      openPermViaKeyboard = false;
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
      if (permMenuEl?.matches(':popover-open')) {
        focusPermItem(target);
      } else {
        openPermViaKeyboard = true;
        permKeyboardTarget = target;
        permTriggerEl?.click();
      }
    }
  }

  function handlePermMenuKeydown(event: KeyboardEvent) {
    if (event.key === 'Tab') {
      if (permMenuEl?.matches(':popover-open')) permMenuEl.hidePopover();
      return;
    }
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      if (permMenuEl?.matches(':popover-open')) permMenuEl.hidePopover();
      permTriggerEl?.focus({ preventScroll: true });
      return;
    }
    if (supportsNativeFocusgroup) return;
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
            ? 0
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
      if (permMenuEl?.matches(':popover-open')) {
        permMenuEl.hidePopover();
      }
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

  function syncCursor() {
    if (!textareaEl) return;
    cursorPos = textareaEl.selectionStart ?? draft.length;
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
      { name: '/scratch', description: 'Start a quick one-off thread in Scratch' },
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
      if (event.key === 'Tab' || (event.key === 'Enter' && !event.shiftKey)) {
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
      if (event.key === 'Enter' && !event.shiftKey) {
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

    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      if (draft.trim() || attachedFiles.length > 0) {
        submitComposer(event.altKey ? 'followUp' : 'steer');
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
            activeFileIdx = idx;
          }}
          onclick={() => applyFileMention(relPath)}
        >
          <Icon name="file-text" size={13} />
          <span class="slash-name">@{relPath}</span>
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
            activeSlashIdx = idx;
          }}
          onclick={() => applySlash(cmd, true)}
        >
          <span class="slash-name">{cmd.name}</span>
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
      class="visually-hidden"
      tabindex="-1"
      aria-label="Attach images or files"
      onchange={handleFileInputChange}
    />

    <label for="ara-prompt-input" class="visually-hidden">
      Message Ara or enter a slash command
    </label>
    <textarea
      bind:this={textareaEl}
      id="ara-prompt-input"
      class="composer-textarea"
      enterkeyhint="send"
      value={draft}
      oninput={(e) => {
        const el = e.currentTarget as HTMLTextAreaElement;
        fileMentionDismissed = false;
        cursorPos = el.selectionStart ?? el.value.length;
        onDraftChange(el.value);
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
          title="{prettyModel} ({modelLabel}) · Switch model (⌘⇧M)"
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
          popovertarget={effortMenuId}
          disabled={!connected || isRunning}
          onpointerdown={handleEffortTriggerPointerDown}
          onkeydown={handleEffortTriggerKeydown}
        >
          <Icon name="brain" size={13} />
          <span class="effort-pill-text">{effortLabel}</span>
          <span class="pill-chevron" aria-hidden="true"><Icon name="chevron-down" size={11} /></span>
        </button>
        <div
          id={effortMenuId}
          bind:this={effortMenuEl}
          popover="auto"
          class="effort-popover"
          ontoggle={handleEffortToggle}
        >
          <div
            bind:this={effortGroupEl}
            {...({ focusgroup: 'menu nomemory' } as Record<string, string>)}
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
        </div>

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
          popovertarget={permMenuId}
          disabled={!connected || isRunning}
          onpointerdown={handlePermTriggerPointerDown}
          onkeydown={handlePermTriggerKeydown}
        >
          <Icon name="shield" size={12} />
          <span class="perm-pill-text">{permLabel}</span>
          <span class="pill-chevron" aria-hidden="true"><Icon name="chevron-down" size={11} /></span>
        </button>
        <div
          id={permMenuId}
          bind:this={permMenuEl}
          popover="auto"
          class="effort-popover perm-popover"
          ontoggle={handlePermToggle}
        >
          <div
            bind:this={permGroupEl}
            {...({ focusgroup: 'menu nomemory' } as Record<string, string>)}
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
        </div>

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
          class="icon-btn attach-btn"
          onclick={() => fileInputEl?.click()}
          disabled={!connected}
          aria-label="Attach images or files"
          title="Attach images or files (or paste from clipboard)"
        >
          <Icon name="paperclip" size={15} />
        </button>
        <span class="enter-hint">
          {isRunning ? 'Enter steers · ⌥Enter queues' : 'Enter to send · ⇧Tab effort'}
        </span>
        {#if isRunning && (draft.trim() || attachedFiles.length > 0)}
          <button
            type="button"
            class="send-btn"
            data-mode="steer"
            onclick={() => submitComposer('steer')}
            aria-label="Steer running turn"
            title="Steer mid-run (Enter)"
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
            title="Stop (Esc)"
          >
            <Icon name="square" size={11} />
          </button>
        {:else}
          <button
            type="submit"
            class="send-btn"
            disabled={!connected || (!draft.trim() && attachedFiles.length === 0)}
            aria-label="Send message"
            title="Send (Enter)"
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
    max-block-size: min(18rem, 27dvh, calc(var(--shell-height, 100dvh) * 0.27));
    overflow: auto;
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface-overlay);
    box-shadow: var(--shadow-pop);
    padding: var(--sp-1);
    display: flex;
    flex-direction: column;
    gap: 1px;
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

  .slash-row[data-active='true'],
  .slash-row:hover {
    background: var(--wash-hover);
  }

  .slash-name {
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--accent-text);
    min-inline-size: 0;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .slash-desc {
    font-size: var(--text-xs);
    color: var(--text-muted);
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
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

  .attachment-remove:hover {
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

  .model-pill:hover:not(:disabled) {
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

  .effort-pill[aria-expanded='true'] {
    background: var(--wash-hover);
    color: var(--text);
  }

  .effort-pill[data-custom='true'][aria-expanded='true'] {
    color: var(--accent-text);
    background: var(--accent-surface);
  }

  .effort-popover {
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface-overlay);
    color: var(--text);
    box-shadow: var(--shadow-pop);
    padding: var(--sp-1);
    min-inline-size: 13.75rem;
    max-inline-size: min(17rem, calc(100vw - 1rem));
  }

  @supports (position-area: block-start) {
    .effort-popover {
      position-anchor: --ara-effort-trigger;
      position-area: block-start span-inline-end;
      position-try-fallbacks: flip-block, flip-inline, flip-block flip-inline;
      inset: auto;
      margin: 0 0 var(--sp-2) 0;
    }
  }

  @supports not (position-area: block-start) {
    .effort-popover {
      position: fixed;
      inset: auto;
      margin: 0;
    }
  }

  .effort-menu {
    display: flex;
    flex-direction: column;
    --menu-check-size: 1rem;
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

  .effort-option:hover:not(:disabled) {
    background: var(--wash-hover);
  }

  .effort-option[aria-checked='true']:hover:not(:disabled) {
    background: var(--accent-surface);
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

  .perm-pill-btn[aria-expanded='true'] {
    background: var(--wash-hover);
    color: var(--text);
  }

  @supports (position-area: block-start) {
    .perm-popover {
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

  .enter-hint {
    font-size: var(--text-2xs);
    color: var(--text-faint);
  }

  @container workspace (inline-size < 30rem) {
    .enter-hint,
    .ctx-tok-extra {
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

  .send-btn:hover:not(:disabled) {
    background: color-mix(in oklab, var(--accent) 88%, var(--ink));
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
      overflow: hidden;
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

    .effort-pill:not([data-custom='true']) .effort-pill-text,
    .perm-pill-btn[data-mode='auto'] .perm-pill-text,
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

    /* Collapse into a sleek single-row T3-style pill while the mobile virtual keyboard is open */
    :global(.app-shell[data-keyboard-open='true']) .composer-box:not(:has(.attachment-strip)),
    :global(.app-shell[data-vv-pinned='true']) .composer-box:not(:has(.attachment-strip)) {
      flex-direction: row;
      align-items: flex-end;
      padding: 0.3rem 0.35rem 0.3rem 0.75rem;
      gap: 0.35rem;
    }

    :global(.app-shell[data-keyboard-open='true']) .composer-box:not(:has(.attachment-strip)) :global(.composer-textarea),
    :global(.app-shell[data-vv-pinned='true']) .composer-box:not(:has(.attachment-strip)) :global(.composer-textarea) {
      flex: 1;
      min-inline-size: 0;
      max-block-size: 4lh;
      align-self: center;
      padding-block: 0.15rem;
    }

    :global(.app-shell[data-keyboard-open='true']) .composer-controls-left,
    :global(.app-shell[data-vv-pinned='true']) .composer-controls-left {
      display: none;
    }

    :global(.app-shell[data-keyboard-open='true']) .composer-footer,
    :global(.app-shell[data-vv-pinned='true']) .composer-footer {
      flex-shrink: 0;
    }
  }
</style>
