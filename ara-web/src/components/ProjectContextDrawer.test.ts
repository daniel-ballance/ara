import { render } from 'svelte/server';
import { expect, it } from 'vitest';
import ProjectContextDrawer from './ProjectContextDrawer.svelte';

it('lists escaped filenames and contextual file actions by section', () => {
  const { body } = render(ProjectContextDrawer, { props: {
    opts: {},
    snapshot: {
      mode: 'chat', scope: 'project', instructions: 'Instructions', instructionsRevision: 'abc',
      uploads: [{
        name: '<script>.svg', sizeBytes: 23, modifiedAt: '', mimeType: 'image/svg+xml', previewKind: 'code',
      }],
      artifacts: [{
        name: 'summary.pdf', sizeBytes: 12, modifiedAt: '', mimeType: 'application/pdf', previewKind: 'download',
      }],
    },
    loading: false, loadError: null, onRefresh: async () => {}, onClose: () => {},
  } });
  expect(body).toContain('aria-label="Agent Instructions"');
  expect(body).toContain('aria-label="Uploads"');
  expect(body).toContain('aria-label="Artifacts"');
  expect(body).toContain('type="file" multiple');
  expect(body).toContain('Remove &lt;script>');
  expect(body).not.toContain('<script>');
  expect(body).toContain('Download summary.pdf');
  expect(body).not.toContain('Remove summary.pdf');
});
