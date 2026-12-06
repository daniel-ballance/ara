import { render } from 'svelte/server';
import { describe, expect, it } from 'vitest';
import SaveCanvasTemplateDialog from './SaveCanvasTemplateDialog.svelte';
import CanvasTemplatePicker from './canvas/CanvasTemplatePicker.svelte';

describe('SaveCanvasTemplateDialog live module mode', () => {
  it('enables Live module export when recipe-backed tiles exist', () => {
    const { body } = render(SaveCanvasTemplateDialog, {
      props: {
        open: false,
        tileCount: 2,
        liveTileCount: 2,
        existingTemplates: [],
        onClose: () => {},
        onSave: async () => true,
      },
    });
    expect(body).toContain('Live module');
    expect(body).toContain('Re-runs live · strips data');
    expect(body).not.toContain('No live recipe tiles');
  });

  it('disables Live module export when Canvas only has static tiles', () => {
    const { body } = render(SaveCanvasTemplateDialog, {
      props: {
        open: false,
        tileCount: 2,
        liveTileCount: 0,
        existingTemplates: [],
        onClose: () => {},
        onSave: async () => true,
      },
    });
    expect(body).toContain('Live module');
    expect(body).toContain('No live recipe tiles');
    expect(body).toContain('disabled');
  });
});

describe('CanvasTemplatePicker live module badge', () => {
  it('renders a Live badge on live_module templates', () => {
    const { body } = render(CanvasTemplatePicker, {
      props: {
        mode: 'split',
        totalTileCount: 1,
        onApplyTemplate: () => {},
        templates: [
          {
            name: 'capacity-health',
            title: 'Capacity & Workflow Health',
            kind: 'live_module',
            description: 'Live NetBox + Kestra module',
            tags: ['ops'],
            source: 'workspace',
            defaultMode: 'replace',
            tileCount: 2,
            tileIds: ['summary_kpis', 'correlated_sites'],
            recipeCount: 1,
            hasInputs: false,
            hasHandlers: false,
            readyOutOfBox: true,
          },
          {
            name: 'static-notes',
            title: 'Static Notes',
            kind: 'template',
            description: 'Static board',
            tags: [],
            source: 'workspace',
            defaultMode: 'replace',
            tileCount: 1,
            tileIds: ['notes'],
            recipeCount: 0,
            hasInputs: false,
            hasHandlers: false,
            readyOutOfBox: true,
          },
        ],
      },
    });
    expect(body).toContain('Capacity &amp; Workflow Health');
    expect(body).toContain('template-live-badge');
    expect(body).toContain('>Live<');
  });
});
