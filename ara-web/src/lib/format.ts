import type { PermissionMode, ReasoningEffort } from './types';

export interface PermissionModeOption {
  value: PermissionMode;
  label: string;
  description: string;
}

export const PERMISSION_MODE_OPTIONS: readonly PermissionModeOption[] = [
  { value: 'auto', label: 'Auto', description: 'Ask on risky commands' },
  { value: 'full', label: 'Full', description: 'Run tools without asking' },
  { value: 'read-only', label: 'Read-only', description: 'Ask before any edit/shell' },
] as const;

export function formatPermissionMode(mode: string | null | undefined): string {
  if (mode === 'full') return 'Full';
  if (mode === 'read-only') return 'Read-only';
  return 'Auto';
}

export interface ReasoningEffortOption {
  value: ReasoningEffort | null;
  label: string;
  description: string;
}

export const REASONING_EFFORT_OPTIONS: readonly ReasoningEffortOption[] = [
  { value: null, label: 'Default', description: 'Model or agent default' },
  { value: 'none', label: 'None', description: 'Disable reasoning' },
  { value: 'minimal', label: 'Minimal', description: 'Lightest reasoning' },
  { value: 'low', label: 'Low', description: 'Fast, brief thinking' },
  { value: 'medium', label: 'Medium', description: 'Balanced depth' },
  { value: 'high', label: 'High', description: 'Deep reasoning' },
  { value: 'xhigh', label: 'Extra', description: 'Extended reasoning' },
  { value: 'max', label: 'Max', description: 'Maximum budget' },
  { value: 'adaptive', label: 'Adaptive', description: 'High at turn start and on errors, low after successful tools' },
] as const;

const EFFORT_LABELS: Record<ReasoningEffort, string> = {
  none: 'None',
  minimal: 'Minimal',
  low: 'Low',
  medium: 'Medium',
  high: 'High',
  xhigh: 'Extra',
  max: 'Max',
  adaptive: 'Adaptive',
};

export function formatEffortLabel(effort: ReasoningEffort | null | undefined): string {
  if (!effort) return 'Default';
  return EFFORT_LABELS[effort] ?? effort;
}

const PROVIDER_DISPLAY_NAMES: Record<string, string> = {
  chatgpt: 'ChatGPT',
  x: 'xAI',
  claude: 'Claude',
  'google-ai': 'Google AI',
  openai: 'OpenAI',
  anthropic: 'Anthropic',
  google: 'Google',
  'google-gla': 'Google',
  'google-vertex': 'Google Vertex',
  xai: 'xAI',
  openrouter: 'OpenRouter',
  groq: 'Groq',
  mistral: 'Mistral',
  ollama: 'Ollama',
  bedrock: 'Bedrock',
};

const UPPER_TOKENS: Record<string, string> = {
  gpt: 'GPT',
  ai: 'AI',
  pro: 'Pro',
  mini: 'Mini',
  nano: 'Nano',
  max: 'Max',
  flash: 'Flash',
  lite: 'Lite',
  codex: 'Codex',
  haiku: 'Haiku',
  sonnet: 'Sonnet',
  opus: 'Opus',
  fable: 'Fable',
  claude: 'Claude',
  gemini: 'Gemini',
  grok: 'Grok',
};

function prettifyProvider(provider: string, profile: string | null): string {
  const key = provider.toLowerCase();
  const base =
    PROVIDER_DISPLAY_NAMES[key] ??
    provider
      .split(/[-_]+/)
      .filter(Boolean)
      .map((part) => part[0].toUpperCase() + part.slice(1))
      .join(' ');
  return profile ? `${base} · ${profile}` : base;
}

function prettifyModelSlug(modelSlug: string, provider: string): string {
  let slug = modelSlug.trim();
  if (!slug) return slug;
  if (/^o\d+(?:-|$)/.test(slug)) return slug;

  if (provider === 'claude' && slug.toLowerCase().startsWith('claude-')) {
    slug = slug.slice('claude-'.length);
  }

  slug = slug.replace(/(?<=\b\d)-(?=\d\b)/g, '.');

  const parts = slug.split('-').filter(Boolean);
  const out: string[] = [];
  for (let i = 0; i < parts.length; i++) {
    const tok = parts[i];
    const low = tok.toLowerCase();
    if (low === 'gpt' && i + 1 < parts.length && /^\d/.test(parts[i + 1])) {
      out.push(`GPT-${parts[i + 1]}`);
      i++;
      continue;
    }
    if (low in UPPER_TOKENS) {
      out.push(UPPER_TOKENS[low]);
    } else if (/^\d/.test(tok)) {
      out.push(tok);
    } else {
      out.push(tok[0].toUpperCase() + tok.slice(1));
    }
  }
  return out.length > 0 ? out.join(' ') : modelSlug;
}

/**
 * Format a model ref as `Model Name (Provider)`, preferring any provider-supplied
 * display name from the server when available.
 */
export function formatPrettyModel(
  modelRef: string,
  serverDisplayName?: string | null,
): string {
  const provided = serverDisplayName?.trim();
  if (provided) return provided;

  const ref = modelRef.trim();
  if (!ref || !ref.includes(':')) return ref;

  const colonIdx = ref.indexOf(':');
  const head = ref.slice(0, colonIdx).trim();
  const slug = ref.slice(colonIdx + 1).trim();
  if (!head || !slug) return ref;

  const atIdx = head.indexOf('@');
  const provider = (atIdx >= 0 ? head.slice(0, atIdx) : head).trim();
  const profile = atIdx >= 0 ? head.slice(atIdx + 1).trim() || null : null;
  if (!provider) return ref;

  const providerLabel = prettifyProvider(provider, profile);
  const modelLabel = prettifyModelSlug(slug, provider.toLowerCase());
  return `${modelLabel} (${providerLabel})`;
}

export { copyTextToClipboard } from '@ara/ui/clipboard';

export function formatDuration(ms: number | null | undefined): string | null {
  if (!ms || ms < 50) return null;
  const secs = ms / 1000;
  if (secs < 10) return `${secs.toFixed(1)}s`;
  if (secs < 60) return `${Math.round(secs)}s`;
  const mins = Math.floor(secs / 60);
  const rem = Math.round(secs % 60);
  return `${mins}m ${rem}s`;
}

export function formatTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return String(n);
}

export function formatRelativeTime(iso: string): string {
  if (!iso) return '';
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return '';
  const diffSec = Math.max(0, Math.round((Date.now() - ts) / 1000));
  if (diffSec < 60) return 'now';
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h`;
  const days = Math.floor(diffSec / 86400);
  if (days < 7) return `${days}d`;
  return new Date(ts).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

export function makeMonogram(name: string | null | undefined): string {
  const clean = (name || 'Ara').trim();
  const parts = clean.split(/[-_\s/]+/).filter(Boolean);
  if (parts.length >= 2) {
    return (parts[0][0] + parts[1][0]).toUpperCase();
  }
  return clean.slice(0, 2).toUpperCase() || 'AR';
}

/** Provider labels and model IDs can use different separators for the same name. */
export function modelSearchKey(value: string): string {
  return value.toLowerCase().replace(/[\s_\u2010-\u2015-]+/g, ' ').trim();
}
