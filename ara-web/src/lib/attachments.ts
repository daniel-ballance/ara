import { inferLanguageFromPath } from './highlight';
import type { UserAttachmentPreview, UserContentPart } from './types';

export const MAX_TEXT_ATTACHMENT_BYTES = 128 * 1024;
export const MAX_BINARY_ATTACHMENT_BYTES = 20 * 1024 * 1024;
export const MAX_ATTACHMENTS_PER_MESSAGE = 10;

const SAFE_IMAGE_MIMES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif']);
const CONVERTIBLE_IMAGE_MIMES = new Set(['image/bmp', 'image/x-ms-bmp', 'image/tiff']);

const EXT_TO_MIME: Record<string, string> = {
  png: 'image/png',
  jpg: 'image/jpeg',
  jpeg: 'image/jpeg',
  webp: 'image/webp',
  gif: 'image/gif',
  bmp: 'image/bmp',
  svg: 'image/svg+xml',
  pdf: 'application/pdf',
  mp3: 'audio/mpeg',
  wav: 'audio/wav',
  ogg: 'audio/ogg',
  m4a: 'audio/mp4',
  mp4: 'video/mp4',
  webm: 'video/webm',
  mov: 'video/quicktime',
  txt: 'text/plain',
  md: 'text/markdown',
  markdown: 'text/markdown',
  json: 'application/json',
  yaml: 'text/yaml',
  yml: 'text/yaml',
  toml: 'application/toml',
  csv: 'text/csv',
  tsv: 'text/tab-separated-values',
  html: 'text/html',
  htm: 'text/html',
  css: 'text/css',
  js: 'text/javascript',
  mjs: 'text/javascript',
  cjs: 'text/javascript',
  ts: 'text/typescript',
  tsx: 'text/typescript',
  jsx: 'text/javascript',
  py: 'text/x-python',
  rs: 'text/x-rust',
  go: 'text/x-go',
  sh: 'text/x-shellscript',
  bash: 'text/x-shellscript',
  zsh: 'text/x-shellscript',
  sql: 'application/sql',
  xml: 'application/xml',
  log: 'text/plain',
};

const TEXT_MIMES = new Set([
  'application/json',
  'application/ld+json',
  'application/xml',
  'application/xhtml+xml',
  'application/javascript',
  'application/typescript',
  'application/yaml',
  'application/x-yaml',
  'application/toml',
  'application/sql',
  'application/x-sh',
  'image/svg+xml',
]);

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

export function normalizeMimeType(rawMime: string | null | undefined, filename?: string): string {
  let mime = (rawMime ?? '').split(';', 1)[0].trim().toLowerCase();
  if (mime === 'image/jpg') mime = 'image/jpeg';
  if (mime && mime !== 'application/octet-stream') return mime;
  const ext = (filename ?? '').split('.').pop()?.toLowerCase() ?? '';
  if (ext && EXT_TO_MIME[ext]) return EXT_TO_MIME[ext];
  return mime || 'application/octet-stream';
}

export function isSafeImageMime(mime: string): boolean {
  return SAFE_IMAGE_MIMES.has(normalizeMimeType(mime));
}

function defaultExtensionForMime(mime: string): string {
  if (mime === 'image/png') return 'png';
  if (mime === 'image/jpeg') return 'jpg';
  if (mime === 'image/webp') return 'webp';
  if (mime === 'image/gif') return 'gif';
  if (mime === 'application/pdf') return 'pdf';
  const sub = mime.split('/')[1]?.replace(/[^a-z0-9]/gi, '');
  return sub || 'bin';
}

function makeFallbackFileName(mime: string, index: number): string {
  const ext = defaultExtensionForMime(mime);
  const stamp = new Date().toTimeString().slice(0, 8).replaceAll(':', '');
  const prefix = mime.startsWith('image/') ? 'screenshot' : 'pasted-file';
  return index > 0 ? `${prefix}-${stamp}-${index + 1}.${ext}` : `${prefix}-${stamp}.${ext}`;
}

function bytesToBase64(bytes: Uint8Array): string {
  // Chunked conversion avoids call-stack limits on multi-megabyte screenshots.
  const CHUNK = 0x8000;
  let binary = '';
  for (let i = 0; i < bytes.length; i += CHUNK) {
    const slice = bytes.subarray(i, Math.min(i + CHUNK, bytes.length));
    binary += String.fromCharCode(...slice);
  }
  return btoa(binary);
}

function estimateBase64Bytes(b64: string): number {
  const trimmed = b64.trim();
  if (!trimmed) return 0;
  const padding = trimmed.endsWith('==') ? 2 : trimmed.endsWith('=') ? 1 : 0;
  return Math.max(0, Math.floor((trimmed.length * 3) / 4) - padding);
}

async function tryConvertImageToPng(file: Blob): Promise<{ bytes: Uint8Array; mime: string } | null> {
  if (typeof createImageBitmap !== 'function' || typeof document === 'undefined') return null;
  try {
    const bitmap = await createImageBitmap(file);
    try {
      const canvas = document.createElement('canvas');
      canvas.width = bitmap.width;
      canvas.height = bitmap.height;
      const ctx = canvas.getContext('2d');
      if (!ctx) return null;
      ctx.drawImage(bitmap, 0, 0);
      const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/png'));
      if (!blob) return null;
      return { bytes: new Uint8Array(await blob.arrayBuffer()), mime: 'image/png' };
    } finally {
      bitmap.close();
    }
  } catch {
    return null;
  }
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

function looksLikeTextFile(mime: string, name: string): boolean {
  if (mime.startsWith('text/') || TEXT_MIMES.has(mime)) return true;
  return inferLanguageFromPath(name) !== null;
}

export async function readFileToComposerAttachment(
  file: File,
  index = 0,
): Promise<{ attachment?: ComposerAttachment; error?: string }> {
  const rawName = file.name?.trim() || '';
  const mime = normalizeMimeType(file.type, rawName);
  const name = rawName || makeFallbackFileName(mime, index);

  if (file.size > MAX_BINARY_ATTACHMENT_BYTES) {
    return {
      error: `Skipped ${name}: exceeds ${formatAttachmentSize(MAX_BINARY_ATTACHMENT_BYTES)} limit`,
    };
  }

  const id = `${name}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;

  // 1. Native vision images (screenshots, PNG/JPEG/WebP/GIF)
  if (SAFE_IMAGE_MIMES.has(mime)) {
    const bytes = new Uint8Array(await file.arrayBuffer());
    const base64 = bytesToBase64(bytes);
    return {
      attachment: {
        id,
        name,
        mimeType: mime,
        size: bytes.byteLength,
        kind: 'image',
        base64,
        previewUrl: `data:${mime};base64,${base64}`,
      },
    };
  }

  // 2. Convertible raster images (e.g. Windows BMP screenshots) -> PNG
  if (CONVERTIBLE_IMAGE_MIMES.has(mime)) {
    const converted = await tryConvertImageToPng(file);
    if (converted && converted.bytes.byteLength <= MAX_BINARY_ATTACHMENT_BYTES) {
      const base64 = bytesToBase64(converted.bytes);
      const pngName = name.replace(/\.[^.]+$/, '') + '.png';
      return {
        attachment: {
          id,
          name: pngName,
          mimeType: converted.mime,
          size: converted.bytes.byteLength,
          kind: 'image',
          base64,
          previewUrl: `data:${converted.mime};base64,${base64}`,
        },
      };
    }
  }

  // 3. Audio / video / PDF -> native multimodal binary parts
  if (mime.startsWith('audio/') || mime.startsWith('video/') || mime === 'application/pdf') {
    const bytes = new Uint8Array(await file.arrayBuffer());
    const base64 = bytesToBase64(bytes);
    const kind = mime.startsWith('audio/')
      ? 'audio'
      : mime.startsWith('video/')
        ? 'video'
        : 'document';
    return {
      attachment: {
        id,
        name,
        mimeType: mime,
        size: bytes.byteLength,
        kind,
        base64,
      },
    };
  }

  // 4. Text & code files -> inline fenced block (preserving existing behavior for all models)
  if (looksLikeTextFile(mime, name)) {
    const sliced =
      file.size > MAX_TEXT_ATTACHMENT_BYTES ? file.slice(0, MAX_TEXT_ATTACHMENT_BYTES) : file;
    const text = await sliced.text();
    if (!text.includes('\u0000')) {
      return {
        attachment: {
          id,
          name,
          mimeType: mime,
          size: file.size,
          kind: 'text',
          textContent: text,
          lang: inferLanguageFromPath(name),
          truncated: file.size > MAX_TEXT_ATTACHMENT_BYTES,
        },
      };
    }
  }

  // 5. Unknown MIME: check if small clean UTF-8 text; otherwise send as binary document attachment
  if (mime === 'application/octet-stream' && file.size <= MAX_TEXT_ATTACHMENT_BYTES) {
    try {
      const bytes = new Uint8Array(await file.arrayBuffer());
      if (!bytes.includes(0)) {
        const decoded = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
        return {
          attachment: {
            id,
            name,
            mimeType: 'text/plain',
            size: bytes.byteLength,
            kind: 'text',
            textContent: decoded,
            lang: inferLanguageFromPath(name),
            truncated: false,
          },
        };
      }
      const base64 = bytesToBase64(bytes);
      return {
        attachment: {
          id,
          name,
          mimeType: mime,
          size: bytes.byteLength,
          kind: 'document',
          base64,
        },
      };
    } catch {
      // Fall through to binary handling below.
    }
  }

  const bytes = new Uint8Array(await file.arrayBuffer());
  const base64 = bytesToBase64(bytes);
  return {
    attachment: {
      id,
      name,
      mimeType: mime,
      size: bytes.byteLength,
      kind: 'document',
      base64,
    },
  };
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
    const mimeType = normalizeMimeType(rawMime);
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
