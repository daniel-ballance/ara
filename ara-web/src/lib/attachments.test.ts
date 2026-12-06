import { describe, expect, it, vi } from 'vitest';
import { readFileToComposerAttachment } from './attachmentIngest';
import {
  MAX_BINARY_ATTACHMENT_BYTES,
  buildUserWireContent,
  extractClipboardFiles,
  parseWireUserContent,
  reportIngestFailure,
} from './attachments';
import { applyAguiEvent, createReducerState } from './stores/reducer';

function makeMockClipboard(opts: {
  items?: Array<{ kind: 'file' | 'string'; file?: File }>;
  files?: File[];
  plainText?: string;
}): DataTransfer {
  const items = (opts.items ?? []).map((it) => ({
    kind: it.kind,
    getAsFile: () => it.file ?? null,
  }));
  return {
    items: items as unknown as DataTransferItemList,
    files: (opts.files ?? []) as unknown as FileList,
    getData: (type: string) => (type === 'text/plain' ? (opts.plainText ?? '') : ''),
  } as unknown as DataTransfer;
}

describe('clipboard file extraction', () => {
  it('extracts a pasted screenshot with no plain text and suppresses default text paste', () => {
    const png = new File([new Uint8Array([0x89, 0x50, 0x4e, 0x47])], 'image.png', {
      type: 'image/png',
    });
    const clip = makeMockClipboard({
      items: [{ kind: 'file', file: png }],
      plainText: '',
    });

    const res = extractClipboardFiles(clip);
    expect(res.files).toHaveLength(1);
    expect(res.files[0].name).toBe('image.png');
    expect(res.suppressDefaultText).toBe(true);
  });

  it('suppresses filename-only text/plain when pasting copied files from OS file managers', () => {
    const pdf = new File([new Uint8Array([0x25, 0x50, 0x44, 0x46])], 'report.pdf', {
      type: 'application/pdf',
    });
    const clip = makeMockClipboard({
      items: [{ kind: 'file', file: pdf }],
      plainText: 'file:///Users/alice/Desktop/report.pdf',
    });

    const res = extractClipboardFiles(clip);
    expect(res.files).toHaveLength(1);
    expect(res.suppressDefaultText).toBe(true);
  });

  it('keeps real text when clipboard contains non-filename text alongside a file', () => {
    const png = new File([new Uint8Array([1, 2, 3])], 'shot.png', { type: 'image/png' });
    const clip = makeMockClipboard({
      items: [{ kind: 'file', file: png }],
      plainText: 'Here is a paragraph of real text',
    });

    const res = extractClipboardFiles(clip);
    expect(res.files).toHaveLength(1);
    expect(res.suppressDefaultText).toBe(false);
  });

  it('returns empty files for plain text paste', () => {
    const clip = makeMockClipboard({
      items: [{ kind: 'string' }],
      plainText: 'hello world',
    });
    const res = extractClipboardFiles(clip);
    expect(res.files).toHaveLength(0);
    expect(res.suppressDefaultText).toBe(false);
  });
});

describe('readFileToComposerAttachment and wire round-trip', () => {
  it('reads PNG screenshots into base64 image attachments with previewUrl', async () => {
    const bytes = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
    const file = new File([bytes], 'screenshot.png', { type: 'image/png' });
    const { attachment, error } = await readFileToComposerAttachment(file);
    expect(error).toBeUndefined();
    expect(attachment?.kind).toBe('image');
    expect(attachment?.mimeType).toBe('image/png');
    expect(attachment?.previewUrl).toMatch(/^data:image\/png;base64,/);

    const built = buildUserWireContent('Check this bug', [attachment!]);
    expect(built.promptText).toBe('Check this bug');
    expect(built.contentParts).toHaveLength(2);
    expect(built.contentParts?.[0]).toEqual({ type: 'text', text: 'Check this bug' });
    expect(built.contentParts?.[1]).toMatchObject({
      type: 'image',
      source: { type: 'data', mimeType: 'image/png' },
      metadata: { filename: 'screenshot.png' },
    });

    const parsed = parseWireUserContent(built.contentParts);
    expect(parsed.text).toBe('Check this bug');
    expect(parsed.attachments).toHaveLength(1);
    expect(parsed.attachments[0].kind).toBe('image');
    expect(parsed.attachments[0].name).toBe('screenshot.png');
    expect(parsed.attachments[0].dataUrl).toBe(attachment?.previewUrl);
  });

  it('keeps plain string wire format when only text/code files are attached', async () => {
    const file = new File(['console.log(42);\n'], 'demo.ts', { type: '' });
    const { attachment } = await readFileToComposerAttachment(file);
    expect(attachment?.kind).toBe('text');
    expect(attachment?.lang).toBe('typescript');

    const built = buildUserWireContent('Review this', [attachment!]);
    expect(built.contentParts).toBeUndefined();
    expect(built.promptText).toContain('Attached `demo.ts`');
    expect(built.promptText).toContain('console.log(42);');
  });

  it('accepts binary documents (PDF and arbitrary zip) without dropping them', async () => {
    const pdf = new File([new Uint8Array([0x25, 0x50, 0x44, 0x46])], 'spec.pdf', {
      type: 'application/pdf',
    });
    const zip = new File([new Uint8Array([0x50, 0x4b, 0x03, 0x04, 0x00, 0x00])], 'bundle.zip', {
      type: 'application/zip',
    });
    const r1 = await readFileToComposerAttachment(pdf);
    const r2 = await readFileToComposerAttachment(zip);
    expect(r1.attachment?.kind).toBe('document');
    expect(r2.attachment?.kind).toBe('document');
    expect(r2.attachment?.base64).toBeTruthy();
  });

  it('rejects files larger than MAX_BINARY_ATTACHMENT_BYTES', async () => {
    const fakeLarge = {
      name: 'huge.png',
      type: 'image/png',
      size: MAX_BINARY_ATTACHMENT_BYTES + 1,
    } as File;
    const { attachment, error } = await readFileToComposerAttachment(fakeLarge);
    expect(attachment).toBeUndefined();
    expect(error).toContain('exceeds');
  });

  it('does not build data URLs for unsafe image MIME types like SVG', () => {
    const parsed = parseWireUserContent([
      {
        type: 'image',
        source: { type: 'data', value: btoa('<svg onload=alert(1)/>'), mimeType: 'image/svg+xml' },
        metadata: { filename: 'xss.svg' },
      },
    ]);
    expect(parsed.attachments).toHaveLength(1);
    expect(parsed.attachments[0].dataUrl).toBeUndefined();
  });

  it('hydrates multimodal user messages in MESSAGES_SNAPSHOT reducer', () => {
    const state = createReducerState();
    applyAguiEvent(state, {
      type: 'MESSAGES_SNAPSHOT',
      messages: [
        {
          id: 'u-1',
          role: 'user',
          content: [
            { type: 'text', text: 'Look at this' },
            {
              type: 'image',
              source: { type: 'data', value: 'iVBORw0KGgo=', mimeType: 'image/png' },
              metadata: { filename: 'shot.png' },
            },
          ],
        },
      ],
    });
    expect(state.items).toHaveLength(1);
    expect(state.items[0]).toMatchObject({
      kind: 'user',
      id: 'u-1',
      text: 'Look at this',
    });
    if (state.items[0].kind === 'user') {
      expect(state.items[0].attachments).toHaveLength(1);
      expect(state.items[0].attachments?.[0].dataUrl).toBe('data:image/png;base64,iVBORw0KGgo=');
    }
  });
});

describe('reportIngestFailure', () => {
  it('tells the user when pasted or dropped files could not be ingested', () => {
    const notify = vi.fn();
    reportIngestFailure(new Error('Failed to fetch dynamically imported module'), 2, notify);
    expect(notify).toHaveBeenCalledWith(expect.stringContaining('Couldn’t attach 2 files'), 'error');
    reportIngestFailure('boom', 1, notify);
    expect(notify).toHaveBeenLastCalledWith('Couldn’t attach the file. Try again.', 'error');
    expect(() => reportIngestFailure(new Error('x'), 1, undefined)).not.toThrow();
  });
});
