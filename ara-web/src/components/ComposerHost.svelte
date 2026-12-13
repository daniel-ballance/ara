<script module lang="ts">
  export { decideComposerEnterAction, type ComposerEnterContext } from '../lib/composerKeyboard';
</script>

<script lang="ts">
  import { decideComposerEnterAction } from '../lib/composerKeyboard';
  import { attachmentDraft } from '../lib/attachmentDrafts.svelte';
  import { createComposerCaret } from '../lib/composerCaret';
  import {
    buildUserWireContent,
    extractClipboardFiles,
    reportIngestFailure,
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
    draftOwner?: object;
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
    draftOwner = {},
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


  let formEl: HTMLFormElement | undefined = $state();
  let textareaEl: HTMLTextAreaElement | undefined = $state();
  let fileInputEl: HTMLInputElement | undefined = $state();
  let activeSlashIdx = $state(0);
  let slashDismissed = $state(false);
  let activeFileIdx = $state(0);
  let fileMentionDismissed = $state(false);
  let cursorPos = $state(0);
  const attachments = $derived(attachmentDraft(draftOwner));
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

  // Rotation and folding can rewrap a draft without an input event.
  $effect(() => {
    if (!composerFocused || !textareaEl || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(caret.schedule);
    observer.observe(textareaEl);
    return () => observer.disconnect();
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
    const target = attachments;
    target.pending++;
    const incoming = Array.from(files);
    return loadIngest().then(({ ingestComposerFiles }) =>
      ingestComposerFiles(incoming, () => target.files.length, (attachment) => {
        target.files = [...target.files, attachment];
      }, onNotify),
    ).catch((err: unknown) => reportIngestFailure(err, incoming.length, onNotify))
      .finally(() => { target.pending--; });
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
    attachments.files = attachments.files.filter((f) => f.id !== id);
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
      { name: '/model', description: 'Choose a model or enter /model provider:name' },
      { name: '/mode', description: 'Set permissions: auto, read-only or full' },
      { name: '/clear', description: 'Start fresh and keep this conversation in history' },
      { name: '/effort', description: 'Set reasoning effort, e.g. /effort high or /effort default' },
      { name: '/scratch', description: 'Start a new chat' },
      { name: '/compact', description: 'Compact thread history (/compact [focus])' },
      { name: '/export', description: 'Export thread transcript (html or jsonl)' },
      { name: '/worktree', description: 'Isolate this thread in a git worktree' },
      { name: '/fork', description: 'Fork this thread into a new branch' },
      { name: '/reload', description: 'Hot-reload core plugins and commands' },
    ];
    const all = [...builtins, ...commands];
    const seen = new Set<string>();
    return all
      .filter((c) => {
        const key = c.name.toLowerCase();
        if (seen.has(key)) return false;
        seen.add(key);
        return key.slice(1).includes(query);
      })
      .sort((a, b) => Number(b.name.toLowerCase() === draft.toLowerCase()) - Number(a.name.toLowerCase() === draft.toLowerCase()))
      .slice(0, 7);
  });

  $effect(() => {
    // Re-open slash menu whenever draft changes back to a slash prefix.
    if (draft.startsWith('/')) {
      slashDismissed = false;
    }
  });

  $effect(() => {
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
    if (executeDirectly && !['/effort', '/mode'].includes(cmd.name)) {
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

    if (event.key === 'Tab' && event.shiftKey) return;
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

    if (event.altKey && event.code === 'KeyE' && !event.metaKey && !event.ctrlKey && !isRunning) {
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
      if (draft.trim() || attachments.files.length > 0) {
        submitComposer(enterAction === 'submit-followup' ? 'followUp' : 'steer');
      }
    }
  }

  function submitComposer(queueMode: 'steer' | 'followUp' = 'steer') {
    const text = draft.trim();
    if (!text && attachments.files.length === 0) return;

    const { promptText, contentParts, displayAttachments } = buildUserWireContent(
      text,
      attachments.files,
    );

    slashDismissed = false;
    fileMentionDismissed = false;
    attachments.files = [];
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
    data-drag-over={isDragOver}
    onsubmit={handleSubmit}
    onpaste={handleFormPaste}
    ondragover={handleDragOver}
    ondragleave={handleDragLeave}
    ondrop={handleDrop}
  >
    <ComposerAttachmentsBar attachedFiles={attachments.files} {removeAttachment} />

    <input
      bind:this={fileInputEl}
      type="file"
      multiple
      hidden
      tabindex="-1"
      aria-hidden="true"
      onchange={handleFileInputChange}
    />

    {#snippet input()}
      <label for="ara-prompt-input" class="visually-hidden">
        Message Ara or enter a slash command
      </label>
      <textarea
        bind:this={textareaEl}
        id="ara-prompt-input"
        class="composer-textarea"
        aria-autocomplete="list"
        aria-controls={fileSuggestions.length || slashSuggestions.length ? 'prompt-suggestions' : undefined}
        aria-activedescendant={fileSuggestions.length ? `prompt-option-${activeFileIdx}` :
          slashSuggestions.length ? `prompt-option-${activeSlashIdx}` : undefined}
        enterkeyhint={touchKeyboardPrimary ? 'enter' : 'send'}
        rows="1"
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
        placeholder={!connected ? 'Connect to an Ara server…' : 'Ask Ara…'}
      ></textarea>
    {/snippet}

    <ComposerFooter
      {input}
      {connected} {isRunning} {modelLabel} {modelDisplayName} {reasoningEffort} {permissionMode}
      {contextMetrics} {contextWindow} {usage} {statusChips}
      {coarsePointer} {touchOnly} hasInput={Boolean(draft.trim() || attachments.files.length)}
      {onOpenModelPicker} {onSetReasoningEffort} {onSetPermissionMode}
      onAttach={() => { void loadIngest().catch(() => {}); fileInputEl?.click(); }} onSteer={() => submitComposer('steer')} {onCancel}
    />
  </form>
</div>

<style>
  .composer-box {
    background: var(--surface-raised);
    border: 1px solid var(--border);
    border-radius: 1.25rem;
    padding: var(--sp-1);
    box-shadow: var(--shadow-float);
    transition: border-color var(--dur-1) var(--ease-out);
  }

  .composer-box:focus-within,
  .composer-box[data-drag-over='true'] {
    border-color: var(--ring);
  }

  .composer-textarea {
    display: block;
    min-inline-size: 0;
    padding-inline: var(--sp-3);
    overflow-y: auto;
    overscroll-behavior-y: contain;
    min-block-size: calc(1lh + 0.3rem);
    max-block-size: calc(12lh + 0.3rem);
    padding-block: var(--sp-2) var(--sp-1);
    line-height: 1.4;
  }

  @container workspace (inline-size < 34rem) {
    .composer-textarea { max-block-size: calc(5lh + 0.3rem); }
  }

  :global(:root[data-keyboard-open='true']) .composer-textarea {
    max-block-size: calc(round(down, clamp(2lh, calc((var(--vv-height, 100dvh) - 9rem) * 0.28), 4lh), 1lh) + 0.3rem);
    scroll-padding-block: 0.15rem;
  }
  @media (max-height: 30rem) {
    .composer-textarea { max-block-size: calc(4lh + 0.3rem); }
  }
  :global(:root[data-vv-cramped='true']) .composer-textarea {
    max-block-size: calc(2lh + 0.3rem);
  }
</style>
