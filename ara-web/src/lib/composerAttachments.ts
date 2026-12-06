import { MAX_ATTACHMENTS_PER_MESSAGE, readFileToComposerAttachment, type ComposerAttachment } from './attachments';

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
