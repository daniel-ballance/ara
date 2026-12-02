<script lang="ts">
  import {
    PERMISSION_MODE_OPTIONS,
    REASONING_EFFORT_OPTIONS,
    formatPrettyModel,
  } from '../lib/format';
  import type { IconName } from '../lib/icons';
  import { attachBackdropLightDismiss, formatRelativeTime } from '../lib/timeline';
  import type {
    CommandSpec,
    ModelChoice,
    PermissionMode,
    PresetChoice,
    ReasoningEffort,
    SessionSummary,
    ThemeChoice,
  } from '../lib/types';
  import Icon from './Icon.svelte';

  interface Props {
    open: boolean;
    sessions: SessionSummary[];
    models: ModelChoice[];
    activeModel: string;
    activeModelDisplayName: string | null;
    reasoningEffort: ReasoningEffort | null;
    permissionMode: PermissionMode;
    commands: CommandSpec[];
    sidebarCollapsed: boolean;
    allWorkExpanded: boolean;
    hasMessages: boolean;
    isRunning: boolean;
    onClose: () => void;
    onNewSession: () => void;
    onForkSession: () => void;
    onSelectSession: (id: string) => void;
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
  }

  let {
    open,
    sessions,
    models,
    activeModel,
    activeModelDisplayName,
    reasoningEffort,
    permissionMode,
    commands,
    sidebarCollapsed,
    allWorkExpanded,
    hasMessages,
    isRunning,
    onClose,
    onNewSession,
    onForkSession,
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

  $effect(() => {
    if (!dialogEl) return;
    const cleanup = attachBackdropLightDismiss(dialogEl);
    return cleanup;
  });

  $effect(() => {
    if (!dialogEl) return;
    if (open && !dialogEl.open) {
      query = '';
      activeIndex = 0;
      dialogEl.showModal();
      queueMicrotask(() => inputEl?.focus());
    } else if (!open && dialogEl.open) {
      dialogEl.close();
    }
  });

  const allEntries = $derived.by((): PaletteEntry[] => {
    const entries: PaletteEntry[] = [
      {
        id: 'act-new',
        group: 'Actions',
        label: 'New session',
        icon: 'square-pen',
        shortcut: '⌘⇧O',
        run: onNewSession,
      },
      ...(hasMessages && !isRunning
        ? [
            {
              id: 'act-fork',
              group: 'Actions',
              label: 'Fork current session',
              icon: 'git-fork' as IconName,
              run: onForkSession,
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
        id: 'act-sidebar',
        group: 'View',
        label: sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar',
        icon: 'panel-left',
        shortcut: '⌘B',
        run: onToggleSidebar,
      },
      {
        id: 'act-work',
        group: 'View',
        label: allWorkExpanded ? 'Collapse all work rows' : 'Expand all work rows',
        icon: 'chevrons-up-down',
        shortcut: '⌘.',
        run: onToggleAllWork,
      },
      {
        id: 'act-settings',
        group: 'Actions',
        label: 'Settings & appearance',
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
    ];

    for (const s of sessions.slice(0, 12)) {
      entries.push({
        id: `sess-${s.session_id}`,
        group: 'Sessions',
        label: s.title || s.session_id.slice(0, 8),
        subtitle: formatRelativeTime(s.updated_at),
        icon: 'terminal',
        run: () => onSelectSession(s.session_id),
      });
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

    const presets: Array<{ id: PresetChoice; label: string }> = [
      { id: 't3-slate', label: 'Preset: T3 Slate' },
      { id: 'omarchy', label: 'Preset: Omarchy (Tokyo Night)' },
      { id: 'paper', label: 'Preset: Paper' },
    ];
    for (const p of presets) {
      entries.push({
        id: `preset-${p.id}`,
        group: 'Appearance',
        label: p.label,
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
    if (!raw) return allEntries.slice(0, 14);
    let targetGroup: string | null = null;
    let needle = raw.toLowerCase();
    if (needle.startsWith('@')) {
      targetGroup = 'Models';
      needle = needle.slice(1).trim();
    } else if (needle.startsWith('#')) {
      targetGroup = 'Sessions';
      needle = needle.slice(1).trim();
    } else if (needle.startsWith('>')) {
      targetGroup = 'Commands';
      needle = needle.slice(1).trim();
    }

    return allEntries
      .filter((e) => {
        if (targetGroup && e.group !== targetGroup) return false;
        if (!needle) return true;
        const hay = `${e.label} ${e.subtitle ?? ''} ${e.group}`.toLowerCase();
        return hay.includes(needle);
      })
      .slice(0, 16);
  });

  $effect(() => {
    if (activeIndex >= filtered.length) activeIndex = 0;
  });

  function handleClose() {
    if (dialogEl) dialogEl.returnValue = '';
    onClose();
  }

  function executeEntry(entry: PaletteEntry) {
    dialogEl?.close();
    entry.run();
  }

  function handleKeydown(event: KeyboardEvent) {
    if (event.isComposing || event.keyCode === 229) return;
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      if (filtered.length > 0) activeIndex = (activeIndex + 1) % filtered.length;
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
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
  class="modal-dialog palette-dialog"
  closedby="any"
  aria-label="Command palette"
  onclose={handleClose}
>
  <div class="palette-search-bar">
    <span class="palette-search-icon" aria-hidden="true">
      <Icon name="search" size={16} />
    </span>
    <label for="ara-palette-input" class="visually-hidden">Search commands, sessions, and models</label>
    <input
      bind:this={inputEl}
      id="ara-palette-input"
      type="search"
      role="combobox"
      aria-expanded="true"
      aria-controls="ara-palette-listbox"
      aria-activedescendant={filtered[activeIndex]?.id}
      class="palette-input"
      bind:value={query}
      onkeydown={handleKeydown}
      placeholder="Type a command, @model, or #session…"
    />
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
          data-active={idx === activeIndex}
          onmouseenter={() => {
            activeIndex = idx;
          }}
          onclick={() => executeEntry(entry)}
        >
          <span class="palette-row-icon">
            <Icon name={entry.icon} size={14} />
          </span>
          <span class="palette-row-label">{entry.label}</span>
          {#if entry.subtitle}
            <span class="palette-row-sub">{entry.subtitle}</span>
          {/if}
          {#if entry.shortcut}
            <span class="kbd-hint">{entry.shortcut}</span>
          {/if}
        </button>
      {/each}
    {/if}
  </div>
</dialog>

<style>
  .palette-search-bar {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    padding: var(--sp-2) var(--sp-3);
    border-block-end: 1px solid var(--border-faint);
  }

  .palette-search-icon {
    display: grid;
    place-items: center;
    color: var(--icon-muted);
  }

  .palette-input {
    flex: 1;
    border: 0;
    background: transparent;
    color: var(--text);
    font-size: var(--text-md);
    outline: none;
    min-inline-size: 0;
  }

  .palette-list {
    padding: var(--sp-2);
    overflow-y: auto;
    overscroll-behavior-y: contain;
    max-block-size: min(56dvh, 24rem);
    display: flex;
    flex-direction: column;
    gap: 1px;
  }

  .palette-group {
    font-size: var(--text-2xs);
    font-weight: 500;
    color: var(--text-muted);
    padding: var(--sp-2) var(--sp-2) var(--sp-0h);
  }

  .palette-group:first-child {
    padding-block-start: var(--sp-0h);
  }

  .palette-row {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    min-block-size: var(--h-row);
    padding-inline: var(--sp-2);
    border: 0;
    border-radius: var(--r-md);
    background: transparent;
    color: var(--text);
    font-size: var(--text-sm);
    text-align: start;
    cursor: pointer;
  }

  .palette-row[data-active='true'] {
    background: var(--wash-hover);
  }

  .palette-row-icon {
    display: grid;
    place-items: center;
    color: var(--icon-muted);
    flex-shrink: 0;
  }

  .palette-row-label {
    flex: 1;
    min-inline-size: 0;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .palette-row-sub {
    font-size: var(--text-xs);
    color: var(--text-muted);
    max-inline-size: 12rem;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .palette-empty {
    margin: var(--sp-4) var(--sp-2);
    font-size: var(--text-sm);
    color: var(--text-muted);
    text-align: center;
  }
</style>
