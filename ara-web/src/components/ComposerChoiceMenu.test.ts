import { render } from 'svelte/server';
import { describe, expect, it } from 'vitest';
import { REASONING_EFFORT_OPTIONS } from '../lib/format';
import ComposerChoiceMenu from './ComposerChoiceMenu.svelte';
import ComposerChoiceSheet from './ComposerChoiceSheet.svelte';

const props = {
  title: 'Reasoning effort',
  triggerId: 'effort-trigger',
  menuId: 'effort-menu',
  titleId: 'effort-title',
  closeLabel: 'Close reasoning effort menu',
  label: 'High',
  value: 'high' as const,
  options: REASONING_EFFORT_OPTIONS,
  disabled: false,
  coarsePointer: false,
  onBeforeOpen: () => {},
  onSelect: () => {},
};

describe('ComposerChoiceMenu (lazy sheet)', () => {
  it('ships only the trigger pill until the menu is first opened', () => {
    const { body } = render(ComposerChoiceMenu, { props });
    expect(body).toContain('id="effort-trigger"');
    expect(body).toContain('aria-haspopup="menu"');
    expect(body).toContain('aria-expanded="false"');
    expect(body).toContain('aria-label="Reasoning effort: High"');
    expect(body).not.toContain('<dialog');
    expect(body).not.toContain('role="menu"');
  });

  it('renders the menu sheet with one checked radio item per option', () => {
    const { body } = render(ComposerChoiceSheet, { props: { ...props, triggerEl: undefined } });
    expect(body).toContain('id="effort-menu"');
    expect(body).toContain('Adaptive');
    expect(body.match(/role="menu"/g)).toHaveLength(1);
    expect(body.match(/role="menuitemradio"/g)).toHaveLength(REASONING_EFFORT_OPTIONS.length);
    expect(body.match(/aria-checked="true"/g)).toHaveLength(1);
    expect(body).toContain('aria-labelledby="effort-trigger"');
  });
});
