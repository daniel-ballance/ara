import type { REASONING_EFFORT_LEVELS } from '../protocol';

export type StatusTone = 'muted' | 'info' | 'accent' | 'success' | 'warning' | 'error';

export type ThemeChoice = 'system' | 'light' | 'dark';

export type PresetChoice = string;

export type ReasoningEffort = (typeof REASONING_EFFORT_LEVELS)[number];

export type PermissionMode = 'auto' | 'full' | 'read-only';

export type ThreadStatus = 'idle' | 'running' | 'needs_approval' | 'needs_answer' | 'error';

export interface StatusChip {
  id: string;
  label: string;
  tone: StatusTone;
}
