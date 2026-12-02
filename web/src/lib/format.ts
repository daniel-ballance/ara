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
] as const;

const EFFORT_LABELS: Record<ReasoningEffort, string> = {
  none: 'None',
  minimal: 'Minimal',
  low: 'Low',
  medium: 'Medium',
  high: 'High',
  xhigh: 'Extra',
  max: 'Max',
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
