/**
 * Composer attachment model shared by the entry chunk: wire encoding/decoding for user messages,
 * size formatting, and synchronous clipboard file detection (paste must decide `preventDefault`
 * in the same task). Reading/converting files lives in the lazy `attachmentIngest.ts`.
 */
import type { UserAttachmentPreview, UserContentPart } from './types';

export const MAX_BINARY_ATTACHMENT_BYTES = 20 * 1024 * 1024;
export const MAX_ATTACHMENTS_PER_MESSAGE = 10;

export const SAFE_IMAGE_MIMES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif']);

export interface ComposerAttachment {
  id: string;
  name: string;
  mimeType: string;
  size: number;
  kind: 'image' | 'text' | 'document' | 'audio' | 'video';
  textContent?: string;
  lang?: string | null;
  truncated?: boolean;
  base64?: string;
  previewUrl?: string;
}

export function formatAttachmentSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) {
    return bytes >= 10 * 1024
      ? `${Math.round(bytes / 1024)} KB`
      : `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** Lower-cased MIME essence without parameters (`image/jpg` → `image/jpeg`); `''` when absent. */
export function canonicalMimeType(rawMime: string | null | undefined): string {
  const mime = (rawMime ?? '').split(';', 1)[0].trim().toLowerCase();
  return mime === 'image/jpg' ? 'image/jpeg' : mime;
}

function isSafeImageMime(mime: string): boolean {
  return SAFE_IMAGE_MIMES.has(canonicalMimeType(mime));
}

export function defaultExtensionForMime(mime: string): string {
  if (mime === 'image/png') return 'png';
  if (mime === 'image/jpeg') return 'jpg';
  if (mime === 'image/webp') return 'webp';
  if (mime === 'image/gif') return 'gif';
  if (mime === 'application/pdf') return 'pdf';
  const sub = mime.split('/')[1]?.replace(/[^a-z0-9]/gi, '');
  return sub || 'bin';
}

function estimateBase64Bytes(b64: string): number {
  const trimmed = b64.trim();
  if (!trimmed) return 0;
  const padding = trimmed.endsWith('==') ? 2 : trimmed.endsWith('=') ? 1 : 0;
  return Math.max(0, Math.floor((trimmed.length * 3) / 4) - padding);
}

function isPlainTextJustFileNames(plainText: string, files: File[]): boolean {
  const trimmed = plainText.trim();
  if (!trimmed) return true;
  const lines = trimmed
    .split(/\r?\n/)
    .map((ln) => ln.trim().replace(/^['"]|['"]$/g, ''))
    .filter(Boolean);
  if (lines.length === 0) return true;
  const names = new Set(files.map((f) => f.name.toLowerCase()).filter(Boolean));
  if (names.size === 0) return false;
  return lines.every((line) => {
    const low = line.toLowerCase();
    if (names.has(low)) return true;
    const normalized = low.replace(/^file:\/\//, '').replaceAll('\\', '/');
    let decoded = normalized;
    try {
      decoded = decodeURIComponent(normalized);
    } catch {
      // keep raw
    }
    const base = decoded.split('/').pop() ?? '';
    return names.has(base);
  });
}

export function extractClipboardFiles(clipboardData: DataTransfer | null): {
  files: File[];
  suppressDefaultText: boolean;
} {
  if (!clipboardData) return { files: [], suppressDefaultText: false };

  const collected: File[] = [];
  if (clipboardData.items && clipboardData.items.length > 0) {
    for (const item of Array.from(clipboardData.items)) {
      if (item.kind !== 'file') continue;
      const file = item.getAsFile();
      if (file) collected.push(file);
    }
  }
  if (collected.length === 0 && clipboardData.files && clipboardData.files.length > 0) {
    collected.push(...Array.from(clipboardData.files));
  }
  if (collected.length === 0) {
    return { files: [], suppressDefaultText: false };
  }

  let plainText = '';
  try {
    plainText = clipboardData.getData('text/plain') || '';
  } catch {
    plainText = '';
  }
  const suppressDefaultText = isPlainTextJustFileNames(plainText, collected);
  return { files: collected, suppressDefaultText };
}

export function buildUserWireContent(
  rawText: string,
  attachments: ComposerAttachment[],
): {
  promptText: string;
  contentParts?: UserContentPart[];
  displayAttachments: UserAttachmentPreview[];
} {
  const textBlocks: string[] = [];
  const trimmed = rawText.trim();
  if (trimmed) textBlocks.push(trimmed);

  const binaryAttachments: ComposerAttachment[] = [];
  for (const file of attachments) {
    if (file.kind === 'text') {
      const fenceLang = file.lang ?? '';
      const truncNote = file.truncated ? ' *(truncated to 128 KB)*' : '';
      textBlocks.push(
        `Attached \`${file.name}\`${truncNote}:\n\`\`\`${fenceLang}\n${file.textContent ?? ''}\n\`\`\``,
      );
    } else if (file.base64) {
      binaryAttachments.push(file);
    }
  }

  const combinedText = textBlocks.join('\n\n');
  if (binaryAttachments.length === 0) {
    return { promptText: combinedText, displayAttachments: [] };
  }

  const contentParts: UserContentPart[] = [];
  if (combinedText) {
    contentParts.push({ type: 'text', text: combinedText });
  }
  const displayAttachments: UserAttachmentPreview[] = [];

  for (const file of binaryAttachments) {
    const partType =
      file.kind === 'image' || file.kind === 'audio' || file.kind === 'video'
        ? file.kind
        : 'document';
    contentParts.push({
      type: partType,
      source: {
        type: 'data',
        value: file.base64!,
        mimeType: file.mimeType,
      },
      metadata: {
        filename: file.name,
        sizeBytes: file.size,
      },
    });
    displayAttachments.push({
      kind: partType,
      name: file.name,
      mimeType: file.mimeType,
      dataUrl: file.previewUrl,
      sizeBytes: file.size,
    });
  }

  return { promptText: combinedText, contentParts, displayAttachments };
}

export function parseWireUserContent(
  content: string | UserContentPart[] | null | undefined,
): { text: string; attachments: UserAttachmentPreview[] } {
  if (typeof content === 'string') {
    return { text: content, attachments: [] };
  }
  if (!Array.isArray(content)) {
    return { text: '', attachments: [] };
  }

  const texts: string[] = [];
  const attachments: UserAttachmentPreview[] = [];

  for (const rawPart of content) {
    if (!rawPart || typeof rawPart !== 'object') continue;
    const part = rawPart as Record<string, unknown>;
    if (part.type === 'text') {
      if (typeof part.text === 'string' && part.text) texts.push(part.text);
      continue;
    }
    const kind =
      part.type === 'image' ||
      part.type === 'audio' ||
      part.type === 'video' ||
      part.type === 'document'
        ? part.type
        : 'document';
    const src = (part.source && typeof part.source === 'object'
      ? (part.source as Record<string, unknown>)
      : null);
    const meta = (part.metadata && typeof part.metadata === 'object'
      ? (part.metadata as Record<string, unknown>)
      : null);
    const rawMime =
      typeof src?.mimeType === 'string'
        ? src.mimeType
        : typeof src?.mime_type === 'string'
          ? src.mime_type
          : kind === 'image'
            ? 'image/png'
            : 'application/octet-stream';
    const mimeType = canonicalMimeType(rawMime) || 'application/octet-stream';
    const name =
      typeof meta?.filename === 'string' && meta.filename.trim()
        ? meta.filename.trim()
        : typeof meta?.name === 'string' && meta.name.trim()
          ? meta.name.trim()
          : `${kind}.${defaultExtensionForMime(mimeType)}`;

    let dataUrl: string | undefined;
    let sizeBytes = typeof meta?.sizeBytes === 'number' ? meta.sizeBytes : undefined;

    if (src?.type === 'data' && typeof src.value === 'string') {
      sizeBytes ??= estimateBase64Bytes(src.value);
      if (kind === 'image' && isSafeImageMime(mimeType)) {
        dataUrl = `data:${mimeType};base64,${src.value}`;
      }
    } else if (src?.type === 'url' && typeof src.value === 'string') {
      if (kind === 'image' && /^https?:\/\//i.test(src.value)) {
        dataUrl = src.value;
      }
    }

    attachments.push({ kind, name, mimeType, dataUrl, sizeBytes });
  }

  return { text: texts.join('\n\n'), attachments };
}

type Notify = (msg: string, tone?: 'info' | 'warning' | 'error') => void;

/**
 * Report a failed lazy attachment ingest (chunk load or file read) instead of silently dropping the
 * pasted/dropped files. Never rethrows, so `void ingestFiles(...)` callers stay rejection-free.
 */
export function reportIngestFailure(error: unknown, fileCount: number, notify: Notify | undefined): void {
  const what = fileCount === 1 ? 'the file' : `${fileCount} files`;
  const detail = error instanceof Error && error.message ? ` (${error.message})` : '';
  notify?.(`Couldn’t attach ${what}${detail}. Try again.`, 'error');
}
