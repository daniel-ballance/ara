import type { Workspace } from './scopeRoutes';

export interface ShortcutStore {
  omnibarOpen: boolean;
  connectionsOpen: boolean;
  workspace: Workspace | null;
  templates: ReadonlyArray<{ name: string }>;
  openNewChat(): void;
  openModule(moduleId: string): void | Promise<void>;
  toggleCopilot(): void;
  toggleAudit(): void;
}

function hasOpenModalDialog(): boolean {
  return Boolean(typeof document !== 'undefined' && document.querySelector('dialog[open]'));
}

export function handleDesktopShortcut(e: KeyboardEvent, store: ShortcutStore): boolean {
  if (e.isComposing || e.altKey || !(e.metaKey || e.ctrlKey)) return false;
  const key = e.key.toLowerCase();

  if (key === 'k' && !e.shiftKey) {
    if (hasOpenModalDialog() && !store.omnibarOpen) return false;
    e.preventDefault();
    store.omnibarOpen = !store.omnibarOpen;
    return true;
  }

  if (hasOpenModalDialog()) return false;

  if (key === 'n' && !e.shiftKey) {
    e.preventDefault();
    store.openNewChat();
    return true;
  }

  if (key === ',' && !e.shiftKey) {
    e.preventDefault();
    store.connectionsOpen = true;
    return true;
  }

  if (key === 'c' && e.shiftKey && store.workspace?.kind === 'module') {
    e.preventDefault();
    store.toggleCopilot();
    return true;
  }

  if (key === 'a' && e.shiftKey) {
    e.preventDefault();
    store.toggleAudit();
    return true;
  }

  if (!e.shiftKey && /^[1-9]$/.test(key)) {
    const target = store.templates[Number(key) - 1];
    if (!target) return false;
    e.preventDefault();
    void store.openModule(target.name);
    return true;
  }

  return false;
}
