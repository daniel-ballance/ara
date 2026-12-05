<script lang="ts">
  import {
    PERMISSION_MODE_OPTIONS,
    REASONING_EFFORT_OPTIONS,
    formatPrettyModel,
  } from '../lib/format';
  import type { IconName } from '../lib/icons';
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
  import { attachBackdropLightDismiss, formatRelativeTime } from '../lib/timeline';
  import type {
    CanvasTemplateSummary,
    CommandSpec,
    CustomThemeMeta,
    ModelChoice,
    PermissionMode,
    PresetChoice,
    ProjectInfo,
    ReasoningEffort,
    SessionSummary,
    ThemeChoice,
    ThreadStatus,
  } from '../lib/types';
  import Icon from './Icon.svelte';

  interface AttentionThreadItem {
    projectId: string;
    threadId: string;
    title: string;
    projectName: string;
    status: ThreadStatus;
  }

  interface RunningThreadItem {
    projectId: string;
    threadId: string;
    title: string;
    projectName: string;
  }

  interface Props {
    open: boolean;
    hubEnabled: boolean;
    projects: ProjectInfo[];
    projectSessions: Record<string, SessionSummary[]>;
    activeProjectId: string;
    attentionThreads: AttentionThreadItem[];
    runningThreads: RunningThreadItem[];
    models: ModelChoice[];
    activeModel: string;
    activeModelDisplayName: string | null;
    reasoningEffort: ReasoningEffort | null;
    permissionMode: PermissionMode;
    commands: CommandSpec[];
    customThemes?: CustomThemeMeta[];
    canvasTemplates?: CanvasTemplateSummary[];
    hasSaveableCanvasTiles?: boolean;
    sidebarCollapsed: boolean;
    filesDrawerOpen: boolean;
    allWorkExpanded: boolean;
    hasMessages: boolean;
    isRunning: boolean;
    onClose: () => void;
    onQuickWork: (initialPrompt?: string) => void;
    onNewSession: () => void;
    onNewThreadInProject: (projectId: string) => void;
    onAddProject: () => void;
    onForkSession: () => void;
    /** The open thread is saved and idle, so it can be settled or brought back. */
    canSettleThread?: boolean;
    threadSettled?: boolean;
    onToggleSettle?: () => void;
    onCompactThread: () => void;
    onExportThread: (format: 'html' | 'jsonl') => void;
    onIsolateWorktree: () => void;
    onToggleFilesDrawer: () => void;
    onSelectSession: (projectId: string, id: string) => void;
    onSelectModel: (ref: string) => void;
    onSetReasoningEffort: (effort: ReasoningEffort | null) => void;
    onSetPermissionMode: (mode: PermissionMode) => void;
    onRunCommand: (cmd: string) => void;
    onToggleSidebar: () => void;
    onToggleAllWork: () => void;
    onSetTheme: (theme: ThemeChoice) => void;
    onSetPreset: (preset: PresetChoice) => void;
    onOpenSettings: () => void;
    onOpenModelDialog: () => void;
    onApplyCanvasTemplate?: (name: string) => void;
    onOpenSaveCanvasTemplate?: () => void;
  }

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
  }: Props = $props();

  interface PaletteEntry {
    id: string;
    group: string;
    label: string;
    subtitle?: string;
    icon: IconName;
    shortcut?: string;
    run: () => void;
  }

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

  const allEntries = $derived.by((): PaletteEntry[] => {
    const entries: PaletteEntry[] = [];

    for (const a of attentionThreads) {
      entries.push({
        id: `attn-${a.projectId}-${a.threadId}`,
        group: 'Needs Attention',
        label: a.title,
        subtitle: `${a.projectName} · ${a.status === 'needs_approval' ? 'Approval required' : 'Waiting for answer'}`,
        icon: a.status === 'needs_approval' ? 'shield-alert' : 'message-circle-question',
        run: () => onSelectSession(a.projectId, a.threadId),
      });
    }

    for (const r of runningThreads) {
      entries.push({
        id: `run-${r.projectId}-${r.threadId}`,
        group: 'Running',
        label: r.title,
        subtitle: `${r.projectName} · Running`,
        icon: 'loader-circle',
        run: () => onSelectSession(r.projectId, r.threadId),
      });
    }

    if (hubEnabled) {
      entries.push({
        id: 'act-quick-work',
        group: 'Actions',
        label: 'New chat',
        subtitle: 'One-off thread not tied to a repo',
        icon: 'sparkles',
        run: () => onQuickWork(),
      });
    }

    entries.push(
      {
        id: 'act-new',
        group: 'Actions',
        label: 'New thread in active project',
        icon: 'square-pen',
        shortcut: '⌘⇧O',
        run: onNewSession,
      },
      ...(hubEnabled
        ? [
            {
              id: 'act-add-proj',
              group: 'Actions',
              label: 'Add project workspace…',
              icon: 'folder-plus' as IconName,
              run: onAddProject,
            },
          ]
        : []),
      ...(canSettleThread && onToggleSettle
        ? [
            {
              id: 'act-settle',
              group: 'Actions',
              label: threadSettled ? 'Un-settle thread' : 'Settle thread',
              subtitle: '⌘⇧S',
              icon: (threadSettled ? 'undo-2' : 'circle-check') as IconName,
              run: onToggleSettle,
            },
          ]
        : []),
      ...(hasMessages && !isRunning
        ? [
            {
              id: 'act-fork',
              group: 'Actions',
              label: 'Fork current thread',
              icon: 'git-fork' as IconName,
              run: onForkSession,
            },
            {
              id: 'act-compact',
              group: 'Actions',
              label: 'Compact thread history',
              subtitle: '/compact',
              icon: 'layers' as IconName,
              run: onCompactThread,
            },
            {
              id: 'act-export-html',
              group: 'Actions',
              label: 'Export transcript (HTML)',
              subtitle: '/export html',
              icon: 'download' as IconName,
              run: () => onExportThread('html'),
            },
            {
              id: 'act-export-jsonl',
              group: 'Actions',
              label: 'Export transcript (JSONL)',
              subtitle: '/export jsonl',
              icon: 'download' as IconName,
              run: () => onExportThread('jsonl'),
            },
          ]
        : []),
      ...(!isRunning
        ? [
            {
              id: 'act-worktree',
              group: 'Actions',
              label: 'Isolate thread in git worktree',
              subtitle: '/worktree',
              icon: 'git-branch' as IconName,
              run: onIsolateWorktree,
            },
          ]
        : []),
      {
        id: 'act-model',
        group: 'Actions',
        label: 'Switch model…',
        subtitle: formatPrettyModel(activeModel, activeModelDisplayName),
        icon: 'chevrons-up-down',
        shortcut: '⌘⇧M',
        run: onOpenModelDialog,
      },
      {
        id: 'act-settings',
        group: 'Actions',
        label: 'Settings',
        subtitle: 'General, appearance, plugins, MCP',
        icon: 'settings',
        shortcut: '⌘,',
        run: onOpenSettings,
      },
      {
        id: 'act-reload',
        group: 'Actions',
        label: 'Reload core plugins',
        icon: 'refresh-cw',
        run: () => onRunCommand('/reload'),
      },
      {
        id: 'act-files-drawer',
        group: 'View',
        label: filesDrawerOpen ? 'Hide changed files drawer' : 'Show changed files drawer',
        icon: 'file-diff',
        run: onToggleFilesDrawer,
      },
      ...(isDesktopLayout
        ? [
            {
              id: 'act-sidebar',
              group: 'View',
              label: sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar',
              icon: 'panel-left' as IconName,
              shortcut: '⌘B',
              run: onToggleSidebar,
            },
          ]
        : []),
      {
        id: 'act-work',
        group: 'View',
        label: allWorkExpanded ? 'Collapse all work rows' : 'Expand all work rows',
        icon: 'chevrons-up-down',
        shortcut: '⌘.',
        run: onToggleAllWork,
      },
    );

    if (hubEnabled && projects.length > 1) {
      for (const proj of projects) {
        entries.push({
          id: `proj-${proj.id}`,
          group: 'Projects',
          label: `New thread in ${proj.name}`,
          subtitle: proj.is_scratch ? 'Chats' : proj.git_branch || proj.path,
          icon: proj.is_scratch ? 'sparkles' : 'folder',
          run: () => onNewThreadInProject(proj.id),
        });
      }
    }

    // Threads across ALL projects (active project first)
    const orderedProjects = [
      ...projects.filter((p) => p.id === activeProjectId),
      ...projects.filter((p) => p.id !== activeProjectId),
    ];
    for (const proj of orderedProjects) {
      const list = projectSessions[proj.id] ?? [];
      for (const s of list.slice(0, 12)) {
        entries.push({
          id: `sess-${proj.id}-${s.session_id}`,
          group: 'Threads',
          label: s.title || 'New thread',
          subtitle: `${proj.name} · ${formatRelativeTime(s.updated_at)}`,
          icon: s.pinned ? 'pin' : 'terminal',
          run: () => onSelectSession(proj.id, s.session_id),
        });
      }
    }

    for (const m of models.slice(0, 20)) {
      entries.push({
        id: `model-${m.model_ref}`,
        group: 'Models',
        label: formatPrettyModel(m.model_ref, m.display_name),
        subtitle: m.model_ref === activeModel ? 'Active' : m.model_ref,
        icon: m.model_ref === activeModel ? 'check' : 'wrench',
        run: () => onSelectModel(m.model_ref),
      });
    }

    for (const opt of REASONING_EFFORT_OPTIONS) {
      const active = reasoningEffort === opt.value;
      entries.push({
        id: `effort-${opt.value ?? 'default'}`,
        group: 'Reasoning Effort',
        label: `Reasoning: ${opt.label}`,
        subtitle: active ? 'Active' : opt.description,
        icon: active ? 'check' : 'brain',
        run: () => onSetReasoningEffort(opt.value),
      });
    }

    for (const opt of PERMISSION_MODE_OPTIONS) {
      const active = permissionMode === opt.value;
      entries.push({
        id: `mode-${opt.value}`,
        group: 'Permission Mode',
        label: `Permissions: ${opt.label}`,
        subtitle: active ? 'Active' : opt.description,
        icon: active ? 'check' : 'shield',
        run: () => onSetPermissionMode(opt.value),
      });
    }

    for (const c of commands) {
      entries.push({
        id: `cmd-${c.name}`,
        group: 'Commands',
        label: c.name,
        subtitle: c.description,
        icon: 'command',
        run: () => onRunCommand(c.name),
      });
    }

    if (hasSaveableCanvasTiles && onOpenSaveCanvasTemplate) {
      entries.push({
        id: 'canvas-save-template',
        group: 'Canvas Templates',
        label: 'Save current Canvas as template…',
        subtitle: 'Export live Canvas tiles to .ara/canvases/ or ~/.ara/canvases/',
        icon: 'download',
        run: () => onOpenSaveCanvasTemplate(),
      });
    }

    if (onApplyCanvasTemplate) {
      for (const tpl of canvasTemplates) {
        if (!tpl.readyOutOfBox) continue;
        entries.push({
          id: `canvas-tpl-${tpl.name}`,
          group: 'Canvas Templates',
          label: `Open Canvas: ${tpl.title}`,
          subtitle: tpl.description || `${tpl.tileCount} tile${tpl.tileCount === 1 ? '' : 's'} · ${tpl.source}`,
          icon: 'app-window',
          run: () => onApplyCanvasTemplate(tpl.name),
        });
      }
    }

    const presets: Array<{ id: PresetChoice; label: string; subtitle?: string }> = [
      { id: 't3-slate', label: 'Preset: T3 Code' },
      { id: 'omarchy', label: 'Preset: Omarchy (Tokyo Night)' },
      { id: 'paper', label: 'Preset: Paper' },
      ...customThemes.map((t) => {
        const modes = Array.isArray(t.modes) && t.modes.length > 0 ? t.modes : [t.dark ? 'dark' : 'light'];
        const modeLabel =
          modes.includes('light') && modes.includes('dark')
            ? 'Light & dark'
            : modes[0] === 'dark'
              ? 'Dark only'
              : 'Light only';
        return {
          id: t.id,
          label: `Preset: ${t.label}`,
          subtitle: t.source ? `${t.source} · ${modeLabel}` : modeLabel,
        };
      }),
    ];
    for (const p of presets) {
      entries.push({
        id: `preset-${p.id}`,
        group: 'Appearance',
        label: p.label,
        subtitle: p.subtitle,
        icon: 'layout-dashboard',
        run: () => onSetPreset(p.id),
      });
    }

    const themes: Array<{ id: ThemeChoice; label: string; icon: IconName }> = [
      { id: 'system', label: 'Theme: System', icon: 'monitor' },
      { id: 'light', label: 'Theme: Light', icon: 'sun' },
      { id: 'dark', label: 'Theme: Dark', icon: 'moon' },
    ];
    for (const t of themes) {
      entries.push({
        id: `theme-${t.id}`,
        group: 'Appearance',
        label: t.label,
        icon: t.icon,
        run: () => onSetTheme(t.id),
      });
    }

    return entries;
  });

  const filtered = $derived.by(() => {
    const raw = query.trim();
    if (!raw) return allEntries.slice(0, 16);
    let targetGroup: string | null = null;
    let needle = raw.toLowerCase();
    if (needle.startsWith('!')) {
      needle = needle.slice(1).trim();
      const attn = allEntries.filter((e) => e.group === 'Needs Attention' || e.group === 'Running');
      if (!needle) return attn;
      return attn.filter((e) => `${e.label} ${e.subtitle ?? ''}`.toLowerCase().includes(needle));
    }
    if (needle.startsWith('@')) {
      targetGroup = 'Models';
      needle = needle.slice(1).trim();
    } else if (needle.startsWith('#')) {
      targetGroup = 'Threads';
      needle = needle.slice(1).trim();
    } else if (needle.startsWith('>')) {
      targetGroup = 'Commands';
      needle = needle.slice(1).trim();
    }

    const matches = allEntries
      .filter((e) => {
        if (targetGroup && e.group !== targetGroup) return false;
        if (!needle) return true;
        const hay = `${e.label} ${e.subtitle ?? ''} ${e.group}`.toLowerCase();
        return hay.includes(needle);
      })
      .slice(0, 16);

    if (hubEnabled && raw && !raw.startsWith('@') && !raw.startsWith('#') && !raw.startsWith('>')) {
      matches.push({
        id: 'act-ask-scratch-query',
        group: 'Quick Work',
        label: `Ask in a new chat: “${raw}”`,
        subtitle: touchOnly
          ? 'Starts a new chat immediately'
          : 'Starts a new chat · ⌘↵ in palette',
        icon: 'sparkles',
        run: () => onQuickWork(raw),
      });
    }

    return matches;
  });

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
