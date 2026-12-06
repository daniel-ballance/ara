import * as clientPerf from '../client-perf';
import type { WorkbenchStore } from './workbench.svelte';
import { SCRATCH_PROJECT_ID } from './workbenchInternals';
import type { PresetChoice, ThemeChoice } from '../types';
import { DEFAULT_THEME_PRESET } from '../themePresets';
import {
  CUSTOM_SEEDS_STORAGE_KEY,
  PRESET_STORAGE_KEY,
  SCRATCH_EXPANDED_KEY,
  SIDEBAR_STORAGE_KEY,
  THEME_STORAGE_KEY,
  TOKEN_REMEMBER_KEY,
  TOKEN_STORAGE_KEY,
} from './preferences';

export function toggleProjectExpanded(this: WorkbenchStore, projectId: string) {
  const currentlyCollapsed = Boolean(this.collapsedProjects[projectId]);
  const nextCollapsed = !currentlyCollapsed;
  this.collapsedProjects = { ...this.collapsedProjects, [projectId]: nextCollapsed };
  if (projectId === SCRATCH_PROJECT_ID) {
    this.scratchExpanded = !nextCollapsed;
    try {
      localStorage.setItem(SCRATCH_EXPANDED_KEY, String(this.scratchExpanded));
    } catch {
      // ignore
    }
  }
  // Lazily hydrate project's session list & event stream when expanded.
  if (!nextCollapsed && !this.projectHealth[projectId]) {
    void this.connectProject(projectId);
  }
}

export function setAuthToken(this: WorkbenchStore, token: string, remember: boolean = this.rememberAuthToken) {
  const next = token.trim();
  if (this.authToken !== next) clientPerf.resetQueueForAuthChange();
  this.authToken = next;
  this.rememberAuthToken = remember;
  try {
    if (this.authToken) sessionStorage.setItem(TOKEN_STORAGE_KEY, this.authToken);
    else sessionStorage.removeItem(TOKEN_STORAGE_KEY);
  } catch {
    // ignore
  }
  try {
    // The token is copied to localStorage only while the user has opted in; opting out removes it.
    if (remember) localStorage.setItem(TOKEN_REMEMBER_KEY, '1');
    else localStorage.removeItem(TOKEN_REMEMBER_KEY);
    if (remember && this.authToken) localStorage.setItem(TOKEN_STORAGE_KEY, this.authToken);
    else localStorage.removeItem(TOKEN_STORAGE_KEY);
  } catch {
    // ignore
  }
}

export function setTheme(this: WorkbenchStore, choice: ThemeChoice) {
  this.theme = choice;
  try {
    localStorage.setItem(THEME_STORAGE_KEY, choice);
  } catch {
    // ignore
  }
  this.applyThemeAttribute();
}

export function setPreset(this: WorkbenchStore, choice: PresetChoice) {
  this.preset = choice;
  try {
    localStorage.setItem(PRESET_STORAGE_KEY, choice);
  } catch {
    // ignore
  }
  this.applyThemeAttribute({ forceSeedSync: true });
}

export function toggleSidebar(this: WorkbenchStore) {
  this.sidebarCollapsed = !this.sidebarCollapsed;
  try {
    localStorage.setItem(SIDEBAR_STORAGE_KEY, String(this.sidebarCollapsed));
  } catch {
    // ignore
  }
}

export function applyThemeAttribute(this: WorkbenchStore, opts?: { forceSeedSync?: boolean }) {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  const meta = document.querySelector('meta[name="color-scheme"]');
  if (this.theme === 'system') {
    root.removeAttribute('data-theme');
    meta?.setAttribute('content', 'light dark');
  } else {
    root.setAttribute('data-theme', this.theme);
    meta?.setAttribute('content', this.theme);
  }
  if (this.preset === DEFAULT_THEME_PRESET) {
    root.removeAttribute('data-preset');
  } else {
    root.setAttribute('data-preset', this.preset);
  }
  // Keep pre-paint inline seed overrides & localStorage cache intact until customizations load
  // (or user explicitly switches presets), preventing FOUC on reload!
  if (!this.customizations.loaded && !opts?.forceSeedSync) {
    return;
  }
  root.style.removeProperty('color-scheme');
  for (const k of ['--canvas', '--sidebar', '--ink', '--accent', '--accent-ink', '--ok', '--warn', '--err', '--code-bg']) {
    root.style.removeProperty(k);
  }
  const customTheme = this.customizations.themes.find((t) => t.id === this.preset);
  try {
    if (customTheme) {
      const modes = Array.isArray(customTheme.modes)
        ? customTheme.modes
        : [customTheme.dark ? 'dark' : 'light'];
      localStorage.setItem(
        CUSTOM_SEEDS_STORAGE_KEY,
        JSON.stringify({
          id: customTheme.id,
          dark: customTheme.dark,
          modes,
          seeds: customTheme.seeds,
        }),
      );
    } else {
      localStorage.removeItem(CUSTOM_SEEDS_STORAGE_KEY);
    }
  } catch {
    // ignore
  }
}
