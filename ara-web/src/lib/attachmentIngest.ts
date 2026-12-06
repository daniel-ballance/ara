/**
 * Composer file ingestion, loaded on the first paste/drop/attach (see `ComposerHost`): MIME
 * sniffing, size limits, base64 encoding, BMP/TIFF → PNG conversion, and text/code inlining.
 */
import { inferLanguageFromPath } from './highlight';
import {
  canonicalMimeType, defaultExtensionForMime, formatAttachmentSize, MAX_ATTACHMENTS_PER_MESSAGE,
  MAX_BINARY_ATTACHMENT_BYTES, SAFE_IMAGE_MIMES, type ComposerAttachment,
} from './attachments';

const MAX_TEXT_ATTACHMENT_BYTES = 128 * 1024;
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

function normalizeMimeType(rawMime: string | null | undefined, filename?: string): string {
  const mime = canonicalMimeType(rawMime);
  if (mime && mime !== 'application/octet-stream') return mime;
  const ext = (filename ?? '').split('.').pop()?.toLowerCase() ?? '';
  if (ext && EXT_TO_MIME[ext]) return EXT_TO_MIME[ext];
  return mime || 'application/octet-stream';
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

export async function ingestComposerFiles(
  files: FileList | File[],
  getCount: () => number,
  append: (attachment: ComposerAttachment) => void,
  onNotify?: (message: string, tone: 'warning') => void,
) {
  const incoming = Array.from(files);
  let skippedLimit = 0;
  for (let i = 0; i < incoming.length; i++) {
    if (getCount() >= MAX_ATTACHMENTS_PER_MESSAGE) {
      skippedLimit += incoming.length - i;
      break;
    }
    try {
      const res = await readFileToComposerAttachment(incoming[i], i);
      if (res.error) {
        onNotify?.(res.error, 'warning');
        continue;
      }
      if (res.attachment) {
        append(res.attachment);
      }
    } catch {
      onNotify?.(`Could not read ${incoming[i].name || 'pasted file'}`, 'warning');
    }
  }
  if (skippedLimit > 0) {
    onNotify?.(
      `Maximum of ${MAX_ATTACHMENTS_PER_MESSAGE} attachments per message reached`,
      'warning',
    );
  }
}
