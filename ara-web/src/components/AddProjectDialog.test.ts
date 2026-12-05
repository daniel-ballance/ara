import { render } from 'svelte/server';
import { describe, expect, it } from 'vitest';
import AddProjectDialog from './AddProjectDialog.svelte';
import addProjectSource from './AddProjectDialog.svelte?raw';

describe('AddProjectDialog folder browser layout', () => {
  it('renders the folder browser container inside the scrollable dialog body', () => {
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
    expect(body).toContain('class="dlg-scroll');
    expect(body).toContain('class="browser-box');
  });

  it('prevents .browser-box from flex-shrinking to zero height on short viewports', () => {
    const browserBoxRule = addProjectSource.match(/\.browser-box\s*\{[^}]*\}/)?.[0] ?? '';
    const browserBarRule = addProjectSource.match(/\.browser-bar\s*\{[^}]*\}/)?.[0] ?? '';
    const dirListRule = addProjectSource.match(/\.dir-list\s*\{[^}]*\}/)?.[0] ?? '';

    expect(browserBoxRule).toMatch(/flex:\s*0\s+0\s+auto|flex-shrink:\s*0/);
    expect(browserBarRule).toMatch(/flex-shrink:\s*0/);
    expect(dirListRule).toMatch(/min-block-size:\s*0/);
    expect(dirListRule).toMatch(/overflow-y:\s*auto/);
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
