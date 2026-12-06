import { render } from 'svelte/server';
import { describe, expect, it } from 'vitest';
import AddProjectDialog from './AddProjectDialog.svelte';

describe('AddProjectDialog folder browser', () => {
  it('labels the folder browser', () => {
    const { body } = render(AddProjectDialog, {
      props: {
        open: false,
        onClose: () => {},
        onBrowse: async () => ({
          path: '/home/user/Code',
          parent: '/home/user',
          isGit: false,
          entries: [],
        }),
        onAdd: async () => null,
        onFetchAgents: async () => [],
      },
    });
    expect(body).toContain('aria-label="Folder browser"');
  });

});

it('offers Code and Chat in a labelled native project form', () => {
  const { body } = render(AddProjectDialog, { props: {
    open: false,
    onClose: () => {},
    onBrowse: async () => ({ path: '/tmp', parent: '/', isGit: false, entries: [] }),
    onAdd: async () => null,
    onFetchAgents: async () => [],
  } });
  expect(body).toContain('<dialog');
  expect(body).toContain('for="proj-mode"');
  expect(body).toContain('value="code"');
  expect(body).toContain('value="chat"');
  expect(body).toContain('Create folder if missing');
  expect(body).not.toContain('Agent Instructions');
  expect(body).not.toContain('Initialize Git');
});
