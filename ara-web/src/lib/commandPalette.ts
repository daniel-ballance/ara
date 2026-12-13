import { BUILTIN_PRESETS } from './themePresets';
import {
  PERMISSION_MODE_OPTIONS,
  REASONING_EFFORT_OPTIONS,
  formatPrettyModel,
} from './format';
import type { IconName } from './icons';
import { formatRelativeTime } from './format';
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
} from './types';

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

export interface PaletteProps {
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

export interface PaletteEntry {
  id: string;
  group: string;
  label: string;
  subtitle?: string;
  icon: IconName;
  shortcut?: string;
  run: () => void;
}

export function buildPaletteEntries({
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
}: Pick<PaletteProps,
  'hubEnabled' | 'projects' | 'projectSessions' | 'activeProjectId' | 'attentionThreads' | 'runningThreads' | 'models' | 'activeModel' | 'activeModelDisplayName' | 'reasoningEffort' | 'permissionMode' | 'commands' | 'sidebarCollapsed' | 'filesDrawerOpen' | 'allWorkExpanded' | 'hasMessages' | 'isRunning' | 'onQuickWork' | 'onNewSession' | 'onNewThreadInProject' | 'onAddProject' | 'onForkSession' | 'onToggleSettle' | 'onCompactThread' | 'onExportThread' | 'onIsolateWorktree' | 'onToggleFilesDrawer' | 'onSelectSession' | 'onSelectModel' | 'onSetReasoningEffort' | 'onSetPermissionMode' | 'onRunCommand' | 'onToggleSidebar' | 'onToggleAllWork' | 'onSetTheme' | 'onSetPreset' | 'onOpenSettings' | 'onOpenModelDialog' | 'onApplyCanvasTemplate' | 'onOpenSaveCanvasTemplate'
> & Required<Pick<PaletteProps, 'customThemes' | 'canvasTemplates' | 'hasSaveableCanvasTiles' | 'canSettleThread' | 'threadSettled'>> & { isDesktopLayout: boolean }): PaletteEntry[] {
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
      subtitle: 'Start fresh · /new or /clear keeps the previous conversation',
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
    for (const s of list) {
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

  for (const m of models) {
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
    ...BUILTIN_PRESETS.map(({ id, label, note }) => ({
      id,
      label: 'Preset: ' + label + (id === 'omarchy' ? ' (' + note + ')' : ''),
    })),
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
}

export function filterPaletteEntries(
  allEntries: PaletteEntry[], query: string,
  { hubEnabled, touchOnly, onQuickWork }: Pick<PaletteProps, 'hubEnabled' | 'onQuickWork'> & { touchOnly: boolean },
): PaletteEntry[] {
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
}
