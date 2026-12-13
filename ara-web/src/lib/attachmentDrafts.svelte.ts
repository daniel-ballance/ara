import type { ComposerAttachment } from './attachments';

class AttachmentDraft {
  pending = 0;
  files = $state.raw<ComposerAttachment[]>([]);
}

// An upload may finish after navigation. Keep it with the originating thread,
// even while its composer is unmounted in a full-width Canvas.
const drafts = new WeakMap<object, AttachmentDraft>();

export function attachmentDraft(owner: object) {
  let draft = drafts.get(owner);
  if (!draft) {
    draft = new AttachmentDraft();
    drafts.set(owner, draft);
  }
  return draft;
}
