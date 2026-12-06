import { describe, expect, it } from 'vitest';
import {
  formatVizValue,
  normalizeUsStateId,
  normalizeWorldCountryKey,
  resolveVizColor,
} from '@ara/ui/visualizers/format';

describe('A2UI visualization helpers', () => {
  it('normalizes US state postal codes, names, and FIPS ids', () => {
    expect(normalizeUsStateId('PA')).toBe('42');
    expect(normalizeUsStateId('pa')).toBe('42');
    expect(normalizeUsStateId('Pennsylvania')).toBe('42');
    expect(normalizeUsStateId('6')).toBe('06');
    expect(normalizeUsStateId('DC')).toBe('11');
  });

  it('normalizes common world country aliases and ISO numeric ids', () => {
    expect(normalizeWorldCountryKey('USA')).toBe('united states of america');
    expect(normalizeWorldCountryKey('UK')).toBe('united kingdom');
    expect(normalizeWorldCountryKey('4')).toBe('004');
  });

  it('resolves safe CSS colors and falls back for unsafe strings', () => {
    expect(resolveVizColor('#d64545', undefined, 0)).toBe('#d64545');
    expect(resolveVizColor('var(--accent)', undefined, 0)).toBe('var(--accent)');
    expect(resolveVizColor(undefined, 'positive', 0)).toBe('var(--ok)');
    expect(resolveVizColor('url(javascript:alert(1))', undefined, 0)).toBe('#3b7ddd');
  });

  it('formats numbers, percentages, currency, and compact values', () => {
    expect(formatVizValue(50.4, 'percent')).toBe('50.4%');
    expect(formatVizValue(null, 'number')).toBe('—');
    expect(formatVizValue(312, 'number')).toBe('312');
    expect(formatVizValue(12500, 'currency')).toContain('12,500');
    expect(formatVizValue(0, 'currency')).toBe('$0');
  });
});
