import type { WorkbenchStore } from './state.svelte';

export interface ShellOverlayState {
  paletteOpen: boolean;
  modelDialogOpen: boolean;
  settingsDialogOpen: boolean;
  addProjectDialogOpen: boolean;
  botsDialogOpen?: boolean;
}

interface ShellEventOptions {
  store: WorkbenchStore;
  overlays: ShellOverlayState;
  getMobileDrawer(): HTMLDialogElement | undefined;
  getComposer(): {
    focusInput(): void;
    closeSlashMenu(): boolean;
    addFiles(files: FileList): void;
    handleExternalPaste(event: ClipboardEvent): boolean;
  } | undefined;
  onWorkspaceDragChange(active: boolean): void;
  closeMobileDrawer(): void;
  openMobileDrawer(): void;
  openPalette(): void;
  isPersistentSidebarViewport(): boolean;
  openModelPicker(): void;
  toggleSettleActiveThread(): void;
  toggleAllWork(): void;
  hasWorkGroups(): boolean;
}

export function createShellEvents(options: ShellEventOptions) {
  const { store, overlays } = options;
  let isWorkspaceDragOver = false;
  let workspaceDragDepth = 0;

  let lastEscAt = 0;

  function handleWindowKeydown(event: KeyboardEvent) {
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
    const mod = event.metaKey || event.ctrlKey;
    const key = event.key.toLowerCase();

    // Ignore global shortcuts while any modal dialog is open (except Escape, handled natively
    // by <dialog>, and the shortcut that toggles the currently open surface closed).
    const anyModalOpen =
      overlays.paletteOpen ||
      overlays.modelDialogOpen ||
      overlays.settingsDialogOpen ||
      overlays.addProjectDialogOpen ||
      overlays.botsDialogOpen ||
      Boolean(options.getMobileDrawer()?.open) ||
      Boolean(document.querySelector('dialog[open]'));

    if (anyModalOpen) {
      if (mod && key === 'k' && overlays.paletteOpen) {
        event.preventDefault();
        overlays.paletteOpen = false;
      } else if (mod && key === 'b' && options.getMobileDrawer()?.open) {
        event.preventDefault();
        options.closeMobileDrawer();
      } else if (mod && event.shiftKey && key === 'm' && overlays.modelDialogOpen) {
        event.preventDefault();
        overlays.modelDialogOpen = false;
      } else if (mod && key === ',' && overlays.settingsDialogOpen) {
        event.preventDefault();
        overlays.settingsDialogOpen = false;
      }
      return;
    }

    if (mod && key === 'k') {
      event.preventDefault();
      options.openPalette();
      return;
    }

    if (mod && key === 'b') {
      event.preventDefault();
      if (options.isPersistentSidebarViewport()) {
        store.toggleSidebar();
      } else {
        options.openMobileDrawer();
      }
      return;
    }

    if (mod && event.shiftKey && key === 'o') {
      event.preventDefault();
      store.newSession();
      options.getComposer()?.focusInput();
      return;
    }

    if (mod && event.shiftKey && key === 'm') {
      event.preventDefault();
      if (store.connected && !store.isRunning) options.openModelPicker();
      return;
    }

    if (mod && event.shiftKey && key === 's') {
      event.preventDefault();
      options.toggleSettleActiveThread();
      return;
    }

    if (mod && key === ',') {
      event.preventDefault();
      overlays.settingsDialogOpen = true;
      return;
    }

    if (mod && event.key === '.') {
      event.preventDefault();
      if (options.hasWorkGroups()) options.toggleAllWork();
      return;
    }

    const activeEl = document.activeElement;
    const inInput =
      activeEl instanceof HTMLInputElement ||
      activeEl instanceof HTMLTextAreaElement ||
      (activeEl instanceof HTMLElement && activeEl.isContentEditable);

    if (event.key === 'Escape') {
      if (options.getComposer()?.closeSlashMenu()) return;
      if (store.isRunning) {
        const now = Date.now();
        if (!store.composerDraft.trim() || now - lastEscAt < 1200) {
          lastEscAt = 0;
          store.cancelActiveRun();
        } else {
          lastEscAt = now;
          store.announce('Press Escape again to stop generation');
        }
        return;
      }
      if (inInput && activeEl instanceof HTMLElement) {
        activeEl.blur();
      }
      return;
    }

    if (!mod && !event.altKey && event.key === '/' && !inInput && store.connected) {
      event.preventDefault();
      store.composerDraft = '/';
      options.getComposer()?.focusInput();
    }
  }

  function hasFileTransfer(event: DragEvent): boolean {
    return Boolean(
      event.dataTransfer?.types && Array.from(event.dataTransfer.types).includes('Files'),
    );
  }

  function resetWorkspaceDrag() {
    workspaceDragDepth = 0;
    isWorkspaceDragOver = false;
    options.onWorkspaceDragChange(false);
  }

  function handleWorkspaceDragEnter(event: DragEvent) {
    if (!store.connected || !hasFileTransfer(event)) return;
    event.preventDefault();
    workspaceDragDepth += 1;
    isWorkspaceDragOver = true;
    options.onWorkspaceDragChange(true);
  }

  function handleWorkspaceDragOver(event: DragEvent) {
    if (!store.connected || !hasFileTransfer(event)) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
    isWorkspaceDragOver = true;
    options.onWorkspaceDragChange(true);
  }

  function handleWorkspaceDragLeave(event: DragEvent) {
    if (!isWorkspaceDragOver) return;
    workspaceDragDepth = Math.max(0, workspaceDragDepth - 1);
    const container = event.currentTarget as HTMLElement | null;
    if (workspaceDragDepth === 0 || !container?.contains(event.relatedTarget as Node | null)) {
      resetWorkspaceDrag();
    }
  }

  function handleWorkspaceDrop(event: DragEvent) {
    resetWorkspaceDrag();
    if (!store.connected || event.defaultPrevented) return;
    if (event.dataTransfer?.files && event.dataTransfer.files.length > 0) {
      event.preventDefault();
      options.getComposer()?.addFiles(event.dataTransfer.files);
    }
  }

  function handleWindowDragOver(event: DragEvent) {
    if (hasFileTransfer(event)) {
      event.preventDefault();
    }
  }

  function handleWindowDrop(event: DragEvent) {
    resetWorkspaceDrag();
    if (hasFileTransfer(event)) {
      event.preventDefault();
    }
  }

  function handleWindowPaste(event: ClipboardEvent) {
    if (!store.connected || document.querySelector("dialog[open]")) return;
    const anyModalOpen =
      overlays.paletteOpen ||
      overlays.modelDialogOpen ||
      overlays.settingsDialogOpen ||
      overlays.addProjectDialogOpen ||
      Boolean(options.getMobileDrawer()?.open);
    if (anyModalOpen) return;

    const target = event.target;
    if (
      target instanceof HTMLInputElement ||
      target instanceof HTMLTextAreaElement ||
      (target instanceof HTMLElement && target.isContentEditable)
    ) {
      return;
    }
    options.getComposer()?.handleExternalPaste(event);
  }

  return {
    handleWindowKeydown, handleWindowPaste, handleWindowDragOver, handleWindowDrop,
    handleWorkspaceDragEnter, handleWorkspaceDragOver, handleWorkspaceDragLeave, handleWorkspaceDrop,
    resetWorkspaceDrag,
  };
}
