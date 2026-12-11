import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createShellEvents, type ShellOverlayState } from './shellEvents';
import type { WorkbenchStore } from './state.svelte';

function makeHarness(overlayOverrides: Partial<ShellOverlayState> & Record<string, boolean | undefined> = {}) {
  const openPalette = vi.fn();
  const handleExternalPaste = vi.fn(() => true);
  const overlays = {
    paletteOpen: false,
    modelDialogOpen: false,
    settingsDialogOpen: false,
    addProjectDialogOpen: false,
    botsDialogOpen: false,
    ...overlayOverrides,
  } as ShellOverlayState;

  const events = createShellEvents({
    store: {
      connected: true,
      isRunning: false,
      composerDraft: '',
      toggleSidebar: vi.fn(),
      newSession: vi.fn(),
      cancelActiveRun: vi.fn(),
      announce: vi.fn(),
    } as unknown as WorkbenchStore,
    overlays,
    getMobileDrawer: () => undefined,
    getComposer: () => ({
      focusInput: vi.fn(),
      closeSlashMenu: () => false,
      addFiles: vi.fn(),
      handleExternalPaste,
    }),
    onWorkspaceDragChange: vi.fn(),
    closeMobileDrawer: vi.fn(),
    openMobileDrawer: vi.fn(),
    openPalette,
    isPersistentSidebarViewport: () => true,
    openModelPicker: vi.fn(),
    toggleSettleActiveThread: vi.fn(),
    toggleAllWork: vi.fn(),
    hasWorkGroups: () => false,
  });

  return { events, overlays, openPalette, handleExternalPaste };
}

describe('createShellEvents modal guards', () => {
  const origDocument = globalThis.document;
  const origHTMLElement = globalThis.HTMLElement;
  const origInput = globalThis.HTMLInputElement;
  const origTextarea = globalThis.HTMLTextAreaElement;

  beforeEach(() => {
    class FakeElement {}
    globalThis.HTMLElement = FakeElement as unknown as typeof HTMLElement;
    globalThis.HTMLInputElement = class extends FakeElement {} as unknown as typeof HTMLInputElement;
    globalThis.HTMLTextAreaElement = class extends FakeElement {} as unknown as typeof HTMLTextAreaElement;
    globalThis.document = {
      activeElement: null,
      querySelector: () => null,
    } as unknown as Document;
  });

  afterEach(() => {
    globalThis.document = origDocument;
    globalThis.HTMLElement = origHTMLElement;
    globalThis.HTMLInputElement = origInput;
    globalThis.HTMLTextAreaElement = origTextarea;
  });

  it('allows Cmd+K and external paste when no modal overlay is open', () => {
    const { events, openPalette, handleExternalPaste } = makeHarness();
    const keyEvent = {
      key: 'k',
      metaKey: true,
      ctrlKey: false,
      shiftKey: false,
      altKey: false,
      defaultPrevented: false,
      isComposing: false,
      keyCode: 75,
      preventDefault: vi.fn(),
    } as unknown as KeyboardEvent;

    events.handleWindowKeydown(keyEvent);
    expect(openPalette).toHaveBeenCalledTimes(1);

    events.handleWindowPaste({ target: null } as unknown as ClipboardEvent);
    expect(handleExternalPaste).toHaveBeenCalledTimes(1);
  });

  it('blocks both global shortcuts and external paste for botsDialogOpen and any future overlay flag', () => {
    for (const flag of [
      { botsDialogOpen: true },
      { futureDialogOpen: true },
    ]) {
      const { events, openPalette, handleExternalPaste } = makeHarness(flag);
      const keyEvent = {
        key: 'k',
        metaKey: true,
        ctrlKey: false,
        shiftKey: false,
        altKey: false,
        defaultPrevented: false,
        isComposing: false,
        keyCode: 75,
        preventDefault: vi.fn(),
      } as unknown as KeyboardEvent;

      events.handleWindowKeydown(keyEvent);
      events.handleWindowPaste({ target: null } as unknown as ClipboardEvent);

      expect(openPalette).not.toHaveBeenCalled();
      expect(handleExternalPaste).not.toHaveBeenCalled();
    }
  });
});
