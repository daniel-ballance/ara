/**
 * Shared formatting, safe palette resolution, and US-state normalization
 * helpers for Ara's extended A2UI visualization components.
 */

export type VizTone = 'neutral' | 'positive' | 'negative' | 'warning' | 'accent';
export type VizValueFormat = 'number' | 'percent' | 'currency' | 'compact';

export const VIZ_SERIES_PALETTE = [
  '#3b7ddd',
  '#d64545',
  '#2f9e66',
  '#d9822b',
  '#8b5cf6',
  '#0ea5a4',
  '#db4c8a',
  '#64748b',
] as const;

const SAFE_COLOR_RE =
  /^(?:#(?:[0-9a-f]{3}|[0-9a-f]{4}|[0-9a-f]{6}|[0-9a-f]{8})|(?:rgb|hsl|oklch|oklab)a?\([0-9.,%\s/-]+\)|var\(--[a-z0-9-]+\))$/i;

export function toneColor(tone?: string): string {
  switch (tone) {
    case 'positive':
      return 'var(--ok)';
    case 'negative':
      return 'var(--err)';
    case 'warning':
      return 'var(--warn)';
    case 'accent':
      return 'var(--accent)';
    default:
      return 'var(--text-muted)';
  }
}

export function resolveVizColor(color: unknown, tone: unknown, index: number): string {
  if (typeof color === 'string') {
    const trimmed = color.trim();
    if (SAFE_COLOR_RE.test(trimmed)) return trimmed;
  }
  if (typeof tone === 'string' && tone !== 'neutral') {
    return toneColor(tone);
  }
  return VIZ_SERIES_PALETTE[index % VIZ_SERIES_PALETTE.length];
}

export function formatVizValue(value: unknown, format?: string): string {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value !== 'number' || !Number.isFinite(value)) return String(value);
  try {
    switch (format) {
      case 'percent': {
        // Values like 50.4 are already percentages; values in [-1, 1] only if explicitly fractional.
        return `${value.toLocaleString(undefined, { maximumFractionDigits: 1 })}%`;
      }
      case 'currency':
        return value.toLocaleString(undefined, {
          style: 'currency',
          currency: 'USD',
          maximumFractionDigits: value === 0 || Math.abs(value) >= 100 ? 0 : 2,
        });
      case 'compact':
        return value.toLocaleString(undefined, {
          notation: 'compact',
          maximumFractionDigits: 1,
        });
      case 'number':
      default:
        return value.toLocaleString(undefined, { maximumFractionDigits: 2 });
    }
  } catch {
    return String(value);
  }
}

/** USPS 2-letter code -> 2-digit FIPS code (matches `us-atlas/states-albers-10m.json` feature IDs). */
export const US_POSTAL_TO_FIPS: Readonly<Record<string, string>> = {
  AL: '01', AK: '02', AZ: '04', AR: '05', CA: '06', CO: '08', CT: '09', DE: '10',
  DC: '11', FL: '12', GA: '13', HI: '15', ID: '16', IL: '17', IN: '18', IA: '19',
  KS: '20', KY: '21', LA: '22', ME: '23', MD: '24', MA: '25', MI: '26', MN: '27',
  MS: '28', MO: '29', MT: '30', NE: '31', NV: '32', NH: '33', NJ: '34', NM: '35',
  NY: '36', NC: '37', ND: '38', OH: '39', OK: '40', OR: '41', PA: '42', RI: '44',
  SC: '45', SD: '46', TN: '47', TX: '48', UT: '49', VT: '50', VA: '51', WA: '53',
  WV: '54', WI: '55', WY: '56', PR: '72',
};

const US_NAME_TO_FIPS: Readonly<Record<string, string>> = {
  alabama: '01', alaska: '02', arizona: '04', arkansas: '05', california: '06',
  colorado: '08', connecticut: '09', delaware: '10', 'district of columbia': '11',
  'washington dc': '11', 'washington, d.c.': '11', florida: '12', georgia: '13',
  hawaii: '15', idaho: '16', illinois: '17', indiana: '18', iowa: '19', kansas: '20',
  kentucky: '21', louisiana: '22', maine: '23', maryland: '24', massachusetts: '25',
  michigan: '26', minnesota: '27', mississippi: '28', missouri: '29', montana: '30',
  nebraska: '31', nevada: '32', 'new hampshire': '33', 'new jersey': '34',
  'new mexico': '35', 'new york': '36', 'north carolina': '37', 'north dakota': '38',
  ohio: '39', oklahoma: '40', oregon: '41', pennsylvania: '42', 'rhode island': '44',
  'south carolina': '45', 'south dakota': '46', tennessee: '47', texas: '48',
  utah: '49', vermont: '50', virginia: '51', washington: '53', 'west virginia': '54',
  wisconsin: '55', wyoming: '56', 'puerto rico': '72',
};

export function normalizeUsStateId(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return '';
  if (/^\d{1,2}$/.test(trimmed)) return trimmed.padStart(2, '0');
  const upper = trimmed.toUpperCase();
  if (Object.prototype.hasOwnProperty.call(US_POSTAL_TO_FIPS, upper)) {
    return US_POSTAL_TO_FIPS[upper];
  }
  const lower = trimmed.toLowerCase();
  if (Object.prototype.hasOwnProperty.call(US_NAME_TO_FIPS, lower)) {
    return US_NAME_TO_FIPS[lower];
  }
  return lower;
}

const WORLD_ALIASES: Readonly<Record<string, string>> = {
  us: 'united states of america',
  usa: 'united states of america',
  'united states': 'united states of america',
  uk: 'united kingdom',
  'great britain': 'united kingdom',
  russia: 'russia',
  'south korea': 'south korea',
  'north korea': 'north korea',
  czechia: 'czechia',
  'czech republic': 'czechia',
};

export function normalizeWorldCountryKey(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return '';
  if (/^\d{1,3}$/.test(trimmed)) return trimmed.padStart(3, '0');
  const lower = trimmed.toLowerCase();
  return WORLD_ALIASES[lower] ?? lower;
}
