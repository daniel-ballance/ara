<script module lang="ts">
  export { decideComposerEnterAction, type ComposerEnterContext } from '../lib/composerKeyboard';
</script>

<script lang="ts">
  import { decideComposerEnterAction } from '../lib/composerKeyboard';
  import { createComposerCaret } from '../lib/composerCaret';
  import {
    buildUserWireContent,
    extractClipboardFiles,
    reportIngestFailure,
    type ComposerAttachment,
  } from '../lib/attachments';
  import {
    COARSE_POINTER_MEDIA_QUERY,
    TOUCH_ONLY_MEDIA_QUERY,
    isCoarsePointer,
    isTouchOnly,
    watchMedia,
  } from '../lib/sheet';
  import { formatTokens } from '../lib/format';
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
  import ComposerAttachmentsBar from './ComposerAttachmentsBar.svelte';
  import ComposerFooter from './ComposerFooter.svelte';
  import ComposerQueueTray from './ComposerQueueTray.svelte';
  import ComposerSlashMenu from './ComposerSlashMenu.svelte';
  import LazyMount from './LazyMount.svelte';
  import { lazyInterruptCards } from '../lib/lazyComponents';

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


  let effortOpen = $state(false);
  let permOpen = $state(false);
  let formEl: HTMLFormElement | undefined = $state();
  let textareaEl: HTMLTextAreaElement | undefined = $state();
  let fileInputEl: HTMLInputElement | undefined = $state();
  let activeSlashIdx = $state(0);
  let slashDismissed = $state(false);
  let activeFileIdx = $state(0);
  let fileMentionDismissed = $state(false);
  let cursorPos = $state(0);
  let attachedFiles = $state<ComposerAttachment[]>([]);
  let isDragOver = $state(false);
  let coarsePointer = $state(isCoarsePointer());
  let touchOnly = $state(isTouchOnly());
  const ANY_FINE_HOVER_QUERY = '(any-pointer: fine) and (any-hover: hover)';
  let hasFineHoverPointer = $state(
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia(ANY_FINE_HOVER_QUERY).matches
      : false,
  );
  const caret = createComposerCaret(() => textareaEl);
  let composerFocused = $state(false);
  let mobileTrayOpen = $state(false);
  // Coarse-pointer devices without a fine hover pointer (phones, touch-only iPads)
  // use Return for newline; desktops and iPads with Magic Keyboard/trackpad use Enter to send.
  const touchKeyboardPrimary = $derived(coarsePointer && !hasFineHoverPointer);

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
    return () => {
      unsubCoarse();
      unsubTouchOnly();
      unsubFineHover();
      caret.cancel();
    };
  });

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

  $effect(() => {
    void draft;
    if (textareaEl) {
      caret.schedule();
    }
  });

  function syncCursor() {
    if (!textareaEl) return;
    cursorPos = textareaEl.selectionStart ?? draft.length;
    caret.schedule();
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

  // File reading/encoding is a lazy module, fetched on the first paste/drop/attach (or a hover/drag
  // that precedes one). Snapshot the FileList now: DataTransfer and <input> lists empty after the event.
  const loadIngest = () => import('../lib/attachmentIngest');

  function ingestFiles(files: FileList | File[]) {
    const incoming = Array.from(files);
    return loadIngest().then(({ ingestComposerFiles }) =>
      ingestComposerFiles(incoming, () => attachedFiles.length, (attachment) => {
        attachedFiles = [...attachedFiles, attachment];
      }, onNotify),
    ).catch((err: unknown) => reportIngestFailure(err, incoming.length, onNotify));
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
      if (!isDragOver) void loadIngest().catch(() => {});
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
  <LazyMount component={lazyInterruptCards} when={interrupts.length > 0 || askUser !== null}>
    {#snippet children(InterruptCards)}
      <InterruptCards
        {interrupts}
        {askUser}
        {isRunning}
        {composerFocused}
        {onInterruptDecision}
        {submittingRequestId}
        {onAskUserSubmit}
      />
    {/snippet}
  </LazyMount>

  <ComposerQueueTray {queue} {onEditQueueItem} {onRemoveQueueItem} />

  <ComposerSlashMenu
    {fileSuggestions} {slashSuggestions} bind:activeFileIdx bind:activeSlashIdx
    {coarsePointer} {applyFileMention} {applySlash}
  />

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
    <ComposerAttachmentsBar {attachedFiles} {removeAttachment} />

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
        caret.schedule();
      }}
      onblur={() => {
        composerFocused = false;
      }}
      oninput={(e) => {
        const el = e.currentTarget as HTMLTextAreaElement;
        fileMentionDismissed = false;
        cursorPos = el.selectionStart ?? el.value.length;
        // The `draft` effect schedules the (rAF-deferred) caret check once per change.
        onDraftChange(el.value);
      }}
      onpaste={handleTextareaPaste}
      onclick={syncCursor}
      onkeyup={syncCursor}
      onkeydown={handleKeydown}
      disabled={!connected}
      placeholder={!connected ? 'Connect to an Ara server…' : touchOnly ? 'Ask Ara…' : 'Ask Ara… (/ or @)'}
    ></textarea>

    <ComposerFooter
      bind:effortOpen bind:permOpen bind:mobileTrayOpen
      {connected} {isRunning} {modelLabel} {modelDisplayName} {reasoningEffort} {permissionMode}
      {contextMetrics} {contextWindow} {usage} {statusChips}
      {coarsePointer} {touchOnly} {touchKeyboardPrimary} hasInput={Boolean(draft.trim() || attachedFiles.length)}
      {onOpenModelPicker} {onSetReasoningEffort} {onSetPermissionMode}
      onAttach={() => { void loadIngest().catch(() => {}); fileInputEl?.click(); }} onSteer={() => submitComposer('steer')} {onCancel}
    />
  </form>
</div>

<style>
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

    /* Single-line mobile idle pill (~46px tall) to maximize vertical reading area. */
    .composer-box[data-compact-idle='true'] {
      flex-direction: row;
      align-items: center;
      border-radius: var(--r-full);
      padding: 0.35rem 0.4rem;
      gap: 0.25rem;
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
  }

  /* Collapse into a compact single-row pill whenever the on-screen keyboard is open
   * (portrait phones, landscape phones, and unfolded Duo 951x669 alike), preserving
   * several lines of transcript above the composer. */
  :global(:is(:root, .app-shell)[data-keyboard-open='true']) .composer-box:not(:has(:global(.attachment-strip))) {
    flex-direction: row;
    align-items: flex-end;
    border-radius: 1.25rem;
    padding: 0.25rem 0.35rem 0.25rem 0.75rem;
    gap: 0.35rem;
  }

  :global(:is(:root, .app-shell)[data-keyboard-open='true']) .composer-box:not(:has(:global(.attachment-strip))) :global(.composer-textarea) {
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

  @media (max-height: 30rem) {
    :global(:is(:root, .app-shell)[data-keyboard-open='true']) .composer-box:not(:has(:global(.attachment-strip))) :global(.composer-textarea) {
      max-block-size: calc(2lh + 0.3rem);
    }
  }
</style>
