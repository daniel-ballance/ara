<script lang="ts">
  import {
    COARSE_POINTER_MEDIA_QUERY,
    DESKTOP_SIDEBAR_MEDIA_QUERY,
    PHONE_MEDIA_QUERY,
    TOUCH_ONLY_MEDIA_QUERY,
    captureOpener,
    isCoarsePointer,
    isTouchOnly,
    restoreOpener,
    watchMedia,
  } from '../lib/sheet';
  import { attachBackdropLightDismiss } from '../lib/sheet';
  import { buildPaletteEntries, filterPaletteEntries, type PaletteEntry, type PaletteProps } from '../lib/commandPalette';
  import Icon from './Icon.svelte';

  let {
    open,
    hubEnabled,
    projects,
    projectSessions,
    activeProjectId,
    attentionThreads,
    runningThreads,
    models,
    activeModel,
    activeModelDisplayName,
    reasoningEffort,
    permissionMode,
    commands,
    customThemes = [],
    canvasTemplates = [],
    hasSaveableCanvasTiles = false,
    sidebarCollapsed,
    filesDrawerOpen,
    allWorkExpanded,
    hasMessages,
    isRunning,
    onClose,
    onQuickWork,
    onNewSession,
    onNewThreadInProject,
    onAddProject,
    onForkSession,
    canSettleThread = false,
    threadSettled = false,
    onToggleSettle,
    onCompactThread,
    onExportThread,
    onIsolateWorktree,
    onToggleFilesDrawer,
    onSelectSession,
    onSelectModel,
    onSetReasoningEffort,
    onSetPermissionMode,
    onRunCommand,
    onToggleSidebar,
    onToggleAllWork,
    onSetTheme,
    onSetPreset,
    onOpenSettings,
    onOpenModelDialog,
    onApplyCanvasTemplate,
    onOpenSaveCanvasTemplate,
  }: PaletteProps = $props();

  let dialogEl: HTMLDialogElement | undefined = $state();
  let inputEl: HTMLInputElement | undefined = $state();
  let query = $state('');
  let activeIndex = $state(0);
  let coarsePointer = $state(isCoarsePointer());
  let touchOnly = $state(isTouchOnly());
  let isDesktopLayout = $state(true);
  let isPhoneLayout = $state(false);
  let keyboardNavActive = $state(false);
  let openerEl: HTMLElement | null = null;

  $effect(() => {
    const unsubCoarse = watchMedia(COARSE_POINTER_MEDIA_QUERY, (matches) => {
      coarsePointer = matches;
    });
    const unsubTouchOnly = watchMedia(TOUCH_ONLY_MEDIA_QUERY, (matches) => {
      touchOnly = matches;
    });
    const unsubDesktop = watchMedia(DESKTOP_SIDEBAR_MEDIA_QUERY, (matches) => {
      isDesktopLayout = matches;
    });
    const unsubPhone = watchMedia(PHONE_MEDIA_QUERY, (matches) => {
      isPhoneLayout = matches;
    });
    return () => {
      unsubCoarse();
      unsubTouchOnly();
      unsubDesktop();
      unsubPhone();
    };
  });

  $effect(() => {
    if (!dialogEl) return;
    return attachBackdropLightDismiss(dialogEl);
  });

  $effect(() => {
    if (!dialogEl) return;
    if (open && !dialogEl.open) {
      query = '';
      activeIndex = 0;
      const coarse = isCoarsePointer();
      keyboardNavActive = !coarse;
      openerEl = captureOpener();
      dialogEl.showModal();
      if (!coarse) {
        queueMicrotask(() => inputEl?.focus());
      }
    } else if (!open && dialogEl.open) {
      dialogEl.close();
    }
  });

  const allEntries = $derived(buildPaletteEntries({
    isDesktopLayout,
    hubEnabled,
    projects,
    projectSessions,
    activeProjectId,
    attentionThreads,
    runningThreads,
    models,
    activeModel,
    activeModelDisplayName,
    reasoningEffort,
    permissionMode,
    commands,
    customThemes,
    canvasTemplates,
    hasSaveableCanvasTiles,
    sidebarCollapsed,
    filesDrawerOpen,
    allWorkExpanded,
    hasMessages,
    isRunning,
    onQuickWork,
    onNewSession,
    onNewThreadInProject,
    onAddProject,
    onForkSession,
    canSettleThread,
    threadSettled,
    onToggleSettle,
    onCompactThread,
    onExportThread,
    onIsolateWorktree,
    onToggleFilesDrawer,
    onSelectSession,
    onSelectModel,
    onSetReasoningEffort,
    onSetPermissionMode,
    onRunCommand,
    onToggleSidebar,
    onToggleAllWork,
    onSetTheme,
    onSetPreset,
    onOpenSettings,
    onOpenModelDialog,
    onApplyCanvasTemplate,
    onOpenSaveCanvasTemplate,
  }));

  const filtered = $derived(filterPaletteEntries(allEntries, query, { hubEnabled, touchOnly, onQuickWork }));

  $effect(() => {
    if (activeIndex >= filtered.length) activeIndex = 0;
  });

  function handleClose() {
    if (dialogEl) dialogEl.returnValue = '';
    const opener = openerEl;
    openerEl = null;
    onClose();
    queueMicrotask(() => restoreOpener(opener, dialogEl));
  }

  function executeEntry(entry: PaletteEntry) {
    openerEl = null;
    dialogEl?.close();
    entry.run();
  }

  function handleKeydown(event: KeyboardEvent) {
    if (event.isComposing || event.keyCode === 229) return;
    if (event.target instanceof HTMLButtonElement) return;
    if (event.key === 'Enter' && (event.metaKey || event.ctrlKey) && hubEnabled && query.trim()) {
      event.preventDefault();
      const prompt = query.trim();
      openerEl = null;
      dialogEl?.close();
      onQuickWork(prompt);
      return;
    }
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      keyboardNavActive = true;
      if (filtered.length > 0) activeIndex = (activeIndex + 1) % filtered.length;
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      keyboardNavActive = true;
      if (filtered.length > 0) activeIndex = (activeIndex - 1 + filtered.length) % filtered.length;
    } else if (event.key === 'Enter') {
      event.preventDefault();
      const picked = filtered[activeIndex];
      if (picked) executeEntry(picked);
    }
  }
</script>

<dialog
  bind:this={dialogEl}
  class="modal-dialog palette-dialog mobile-sheet"
  {...{ closedby: 'any' } as Record<string, string>}
  aria-label="Command palette"
  onclose={handleClose}
  onkeydown={handleKeydown}
>
  <!-- svelte-ignore a11y_autofocus -->
  <div
    class="palette-search-bar"
    tabindex="-1"
    data-sheet-focus-root=""
    autofocus={coarsePointer ? true : undefined}
  >
    <span class="palette-search-icon" aria-hidden="true">
      <Icon name="search" size={16} />
    </span>
    <label for="ara-palette-input" class="visually-hidden">Search commands, threads, projects, and models</label>
    <input
      bind:this={inputEl}
      id="ara-palette-input"
      type="text"
      inputmode="search"
      enterkeyhint="search"
      autocomplete="off"
      spellcheck={false}
      role="combobox"
      aria-expanded="true"
      aria-controls="ara-palette-listbox"
      aria-activedescendant={filtered[activeIndex]?.id}
      class="palette-input"
      bind:value={query}
      placeholder={isPhoneLayout || touchOnly
        ? 'Search actions, threads…'
        : 'Search actions, !attention, #threads, @models…'}
    />
    {#if query.length > 0}
      <button
        type="button"
        class="icon-btn palette-clear-btn"
        onclick={() => {
          query = '';
          inputEl?.focus();
        }}
        aria-label="Clear search"
        title="Clear search"
      >
        <Icon name="circle-x" size={14} />
      </button>
    {/if}
    <button type="button" class="icon-btn" onclick={() => dialogEl?.close()} aria-label="Close">
      <Icon name="x" size={15} />
    </button>
  </div>

  <div id="ara-palette-listbox" class="palette-list" role="listbox" aria-label="Results">
    {#if filtered.length === 0}
      <p class="palette-empty">No matching actions.</p>
    {:else}
      {#each filtered as entry, idx (entry.id)}
        {#if idx === 0 || filtered[idx - 1].group !== entry.group}
          <div class="palette-group">{entry.group}</div>
        {/if}
        <button
          id={entry.id}
          type="button"
          role="option"
          aria-selected={idx === activeIndex}
          class="palette-row"
          data-active={idx === activeIndex && (!coarsePointer || keyboardNavActive)}
          onmouseenter={() => {
            if (!coarsePointer) activeIndex = idx;
          }}
          onclick={() => executeEntry(entry)}
        >
          <span class="palette-row-icon" aria-hidden="true">
            <Icon name={entry.icon} size={15} />
          </span>
          <span class="palette-row-main">
            <span class="palette-row-label">{entry.label}</span>
            {#if entry.subtitle}
              <span class="palette-row-sub">{entry.subtitle}</span>
            {/if}
          </span>
          {#if entry.shortcut}
            <kbd class="kbd-hint">{entry.shortcut}</kbd>
          {/if}
        </button>
      {/each}
    {/if}
  </div>
</dialog>

<style>
  @media (width > 34rem) {
    .palette-dialog {
      inline-size: min(36rem, calc(100vw - 2rem));
      max-block-size: min(76dvh, 36rem, calc(var(--vv-height, 100dvh) - 1.5rem));
      margin-block-start: min(12dvh, 5.5rem);
      padding: 0;
      overflow: hidden;
    }
  }

  .palette-dialog[open] {
    display: flex;
    flex-direction: column;
  }

  .palette-search-bar {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    padding: var(--sp-2h, 0.625rem) var(--sp-3);
    border-bottom: 1px solid var(--border-faint);
    flex-shrink: 0;
  }

  :global(:root[data-keyboard-open='true']) .palette-search-bar,
  :global(:root[data-vv-pinned='true']) .palette-search-bar {
    padding-block: var(--sp-1h);
  }

  .palette-search-icon {
    color: var(--icon-muted);
    display: grid;
    place-items: center;
    flex-shrink: 0;
  }

  .palette-input {
    flex: 1;
    min-inline-size: 0;
    border: 0;
    background: transparent;
    color: var(--text);
    font-size: var(--text-sm);
    outline: none;
  }

  /* Replace WebKit's unlabeled native search cancel control with our labeled button */
  .palette-input::-webkit-search-cancel-button {
    -webkit-appearance: none;
    appearance: none;
  }

  .palette-clear-btn {
    flex-shrink: 0;
  }

  .palette-list {
    flex: 1;
    min-block-size: 0;
    overflow-y: auto;
    overscroll-behavior-y: contain;
    padding: var(--sp-1h) var(--sp-2) var(--sp-2);
    display: flex;
    flex-direction: column;
    gap: 1px;
  }

  .palette-group {
    font-size: var(--text-2xs);
    font-weight: 600;
    color: var(--text-muted);
    padding: var(--sp-2) var(--sp-2) var(--sp-0h);
  }

  .palette-row {
    all: unset;
    display: flex;
    align-items: center;
    gap: var(--sp-2h, 0.625rem);
    min-block-size: var(--h-row);
    padding: 0.45rem var(--sp-2);
    border-radius: var(--r-md);
    cursor: pointer;
    color: var(--text);
    box-sizing: border-box;
    transition: background-color var(--dur-1) var(--ease-out);
  }

  .palette-row[data-active='true'] {
    background: var(--wash-hover);
  }

  @media (hover: hover) {
    .palette-row:hover {
      background: var(--wash-hover);
    }
  }

  .palette-row:active {
    background: var(--wash-press);
  }

  .palette-row:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
  }

  @media (hover: none) and (pointer: coarse) {
    .kbd-hint {
      display: none;
    }
  }

  .palette-row-icon {
    color: var(--icon-muted);
    display: grid;
    place-items: center;
    flex-shrink: 0;
  }

  .palette-row-main {
    flex: 1;
    min-inline-size: 0;
    display: flex;
    flex-direction: column;
  }

  .palette-row-label {
    font-size: var(--text-sm);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .palette-row-sub {
    font-size: var(--text-2xs);
    color: var(--text-muted);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .palette-empty {
    margin: 0;
    padding: var(--sp-4);
    text-align: center;
    font-size: var(--text-sm);
    color: var(--text-muted);
  }
</style>
