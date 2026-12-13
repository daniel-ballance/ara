import { render } from 'svelte/server';
import { expect, it } from 'vitest';
import ThreadDialog from './ThreadDialog.svelte';

it('explains the file impact before permanent deletion and puts Cancel first', () => {
  for (const scratch of [true, false]) {
    const { body } = render(ThreadDialog, { props: {
      scratch, title: 'Travel plans', onConfirm: () => {}, onClose: () => {},
    } });
    expect(body).toContain('Travel plans');
    expect(body).toContain(scratch ? 'workspace files, including uploads' : 'Project files stay on disk');
    expect(body.indexOf('Cancel')).toBeLessThan(body.indexOf('Delete permanently'));
  }
});
