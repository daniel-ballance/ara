import { CANVAS_SPLIT_MIN, CANVAS_SPLIT_MAX, CANVAS_SPLIT_DEFAULT } from '../canvasSplit';
import { DEFAULT_AUTO_SETTLE_DAYS, DEFAULT_SIDEBAR_LAYOUT, type SidebarLayout } from '../threadLifecycle';
import type { ThemeChoice, PresetChoice } from '../types';
import { DEFAULT_THEME_PRESET } from '../themePresets';

export const LAST_CHAT_AGENT_KEY = 'ara.web.lastChatAgent';

export function readLocalPreference(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

export function writeLocalPreference(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    // Storage is optional in private or restricted browser contexts.
  }
}

export const TOKEN_STORAGE_KEY = 'ara.web.authToken';
export const TOKEN_REMEMBER_KEY = 'ara.web.rememberAuthToken';
export const THEME_STORAGE_KEY = 'ara.web.theme';
export const PRESET_STORAGE_KEY = 'ara.web.preset';
export const CUSTOM_SEEDS_STORAGE_KEY = 'ara.web.customThemeSeeds';
export const SIDEBAR_STORAGE_KEY = 'ara.web.sidebarCollapsed';
export const SCRATCH_EXPANDED_KEY = 'ara.web.scratchExpanded';
export const AUTO_SETTLE_STORAGE_KEY = 'ara.web.autoSettleDays';
export const SIDEBAR_LAYOUT_STORAGE_KEY = 'ara.web.sidebarLayout';
export const STAGE_SPLIT_STORAGE_KEY = 'ara.web.stageSplitRatio';
export const LAST_ROUTE_STORAGE_KEY = 'ara.web.lastRoute';
export const PRESET_SLUG_RE = /^[a-z0-9][a-z0-9-]{0,47}$/;

/** Opt-in "remember on this device": iOS clears sessionStorage whenever an installed PWA is killed. */
export function readRememberToken(): boolean {
  try {
    return localStorage.getItem(TOKEN_REMEMBER_KEY) === '1';
  } catch {
    return false;
  }
}

export function readStoredToken(): string {
  try {
    const session = sessionStorage.getItem(TOKEN_STORAGE_KEY);
    if (session) return session;
  } catch {
    // fall through to the remembered copy
  }
  if (!readRememberToken()) return '';
  try {
    return localStorage.getItem(TOKEN_STORAGE_KEY) ?? '';
  } catch {
    return '';
  }
}

export function readStoredTheme(): ThemeChoice {
  try {
    const val = localStorage.getItem(THEME_STORAGE_KEY);
    if (val === 'light' || val === 'dark' || val === 'system') return val;
  } catch {
    // ignore
  }
  return 'system';
}

export function readStoredPreset(): PresetChoice {
  try {
    const val = localStorage.getItem(PRESET_STORAGE_KEY);
    if (val && PRESET_SLUG_RE.test(val)) return val;
  } catch {
    // ignore
  }
  return DEFAULT_THEME_PRESET;
}

export function readStoredSidebarCollapsed(): boolean {
  try {
    return localStorage.getItem(SIDEBAR_STORAGE_KEY) === 'true';
  } catch {
    return false;
  }
}

export function readStoredSidebarLayout(): SidebarLayout {
  try {
    const raw = localStorage.getItem(SIDEBAR_LAYOUT_STORAGE_KEY);
    return raw === 'inbox' || raw === 'folders' ? raw : DEFAULT_SIDEBAR_LAYOUT;
  } catch {
    return DEFAULT_SIDEBAR_LAYOUT;
  }
}

export function readStoredAutoSettleDays(): number | null {
  try {
    const raw = localStorage.getItem(AUTO_SETTLE_STORAGE_KEY);
    if (raw === 'off') return null;
    const val = Number(raw);
    return raw !== null && Number.isFinite(val) && val > 0 ? val : DEFAULT_AUTO_SETTLE_DAYS;
  } catch {
    return DEFAULT_AUTO_SETTLE_DAYS;
  }
}

export function readStoredScratchExpanded(): boolean {
  try {
    return localStorage.getItem(SCRATCH_EXPANDED_KEY) === 'true';
  } catch {
    return false;
  }
}

export function readPersistedLastRoute(): { projectId: string; threadId: string } | null {
  try {
    const raw = localStorage.getItem(LAST_ROUTE_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as { projectId?: unknown; threadId?: unknown };
    if (
      typeof parsed?.projectId === 'string' &&
      parsed.projectId.trim() &&
      typeof parsed?.threadId === 'string' &&
      parsed.threadId.trim()
    ) {
      return { projectId: parsed.projectId, threadId: parsed.threadId };
    }
  } catch {
    // ignore storage errors
  }
  return null;
}

export function persistLastRoute(projectId: string, threadId: string): void {
  if (!projectId || !threadId) return;
  try {
    localStorage.setItem(
      LAST_ROUTE_STORAGE_KEY,
      JSON.stringify({ projectId, threadId, updatedAt: Date.now() }),
    );
  } catch {
    // ignore storage errors
  }
}

export function readStoredStageSplitRatio(): number {
  try {
    const val = Number(localStorage.getItem(STAGE_SPLIT_STORAGE_KEY));
    if (Number.isFinite(val) && val >= CANVAS_SPLIT_MIN && val <= CANVAS_SPLIT_MAX) return val;
  } catch {
    // ignore
  }
  return CANVAS_SPLIT_DEFAULT;
}
