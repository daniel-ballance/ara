export const DEFAULT_THEME_PRESET = 't3-slate';

export const BUILTIN_PRESETS = [
  { id: DEFAULT_THEME_PRESET, label: 'T3 Code', note: 'Neutral near-black', canvas: ['#fcfcfc', '#0a0a0a'] },
  { id: 'omarchy', label: 'Omarchy', note: 'Tokyo Night', canvas: ['#e6e7ed', '#1a1b26'] },
  { id: 'paper', label: 'Paper', note: 'Warm ink', canvas: ['#faf8f3', '#1c1a17'] },
] as const;
