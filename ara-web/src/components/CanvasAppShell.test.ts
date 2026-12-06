import { createRawSnippet } from 'svelte';
import { render } from 'svelte/server';
import { expect, it } from 'vitest';
import CanvasAppShell from './CanvasAppShell.svelte';

const snippet = (html: string) => createRawSnippet(() => ({ render: () => html }));

function renderShell(compactViewport: boolean) {
  return render(CanvasAppShell, { props: {
    copilotOpen: true, compactViewport, onCloseCopilot: () => {},
    canvas: snippet('<div>canvas</div>'), copilot: snippet('<div>copilot</div>'),
  } }).body;
}

it('gives the compact copilot sheet a one-tap accessible Close button above the chat', () => {
  const body = renderShell(true);
  const sheet = body.slice(body.indexOf('<dialog'));
  expect(sheet).toContain('aria-label="Close copilot"');
  expect(sheet.indexOf('aria-label="Close copilot"')).toBeLessThan(sheet.indexOf('copilot</div>'));
});

it('keeps the side-by-side copilot rail free of the sheet Close button', () => {
  const body = renderShell(false);
  expect(body).not.toContain('<dialog');
  expect(body).not.toContain('Close copilot');
  expect(body).toContain('copilot</div>');
});
