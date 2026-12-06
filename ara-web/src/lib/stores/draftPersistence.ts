import { threadKey } from './threadRegistry.svelte';

const DRAFTS_STORAGE_KEY = 'ara.web.drafts';
const MAX_PERSISTED_DRAFTS = 24;
const MAX_DRAFT_CHARS = 16_384;
const DRAFT_SAVE_DEBOUNCE_MS = 250;

type DraftMap = Record<string, { text: string; updatedAt: number }>;

function readDraftMap(): DraftMap {
  try {
    const raw = localStorage.getItem(DRAFTS_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    if (!parsed || typeof parsed !== 'object') return {};
    const out: DraftMap = {};
    for (const [key, entry] of Object.entries(parsed)) {
      if (typeof entry === 'string') {
        if (entry) out[key] = { text: entry.slice(0, MAX_DRAFT_CHARS), updatedAt: 0 };
      } else if (entry && typeof entry === 'object') {
        const rec = entry as { text?: unknown; updatedAt?: unknown };
        if (typeof rec.text === 'string' && rec.text) {
          out[key] = {
            text: rec.text.slice(0, MAX_DRAFT_CHARS),
            updatedAt: typeof rec.updatedAt === 'number' && Number.isFinite(rec.updatedAt) ? rec.updatedAt : 0,
          };
        }
      }
    }
    return out;
  } catch {
    return {};
  }
}

function writeDraftMap(map: DraftMap): void {
  try {
    const entries = Object.entries(map)
      .filter(([, v]) => Boolean(v.text))
      .sort((a, b) => b[1].updatedAt - a[1].updatedAt)
      .slice(0, MAX_PERSISTED_DRAFTS);
    if (entries.length === 0) {
      localStorage.removeItem(DRAFTS_STORAGE_KEY);
      return;
    }
    const bounded: DraftMap = {};
    for (const [k, v] of entries) {
      bounded[k] = { text: v.text.slice(0, MAX_DRAFT_CHARS), updatedAt: v.updatedAt };
    }
    localStorage.setItem(DRAFTS_STORAGE_KEY, JSON.stringify(bounded));
  } catch {
    // ignore storage quota errors
  }
}

function readPersistedDraft(projectId: string, threadId: string): string {
  const map = readDraftMap();
  return map[threadKey(projectId, threadId)]?.text ?? '';
}

export class DraftPersistence {
  private pendingDraftWrites = new Map<string, string>();
  private draftSaveTimer: ReturnType<typeof setTimeout> | null = null;

  constructor(private readonly draftDebounceMs = DRAFT_SAVE_DEBOUNCE_MS) {}

  read(projectId: string, threadId: string): string {
    return this.pendingDraftWrites.get(threadKey(projectId, threadId)) ?? readPersistedDraft(projectId, threadId);
  }

  /** Synchronously flush any debounced composer drafts into localStorage (safe before suspend/reload). */
  flushDrafts(): void {
    if (this.draftSaveTimer !== null) {
      clearTimeout(this.draftSaveTimer);
      this.draftSaveTimer = null;
    }
    if (this.pendingDraftWrites.size === 0) return;
    const map = readDraftMap();
    const now = Date.now();
    for (const [key, text] of this.pendingDraftWrites) {
      if (text) {
        map[key] = { text: text.slice(0, MAX_DRAFT_CHARS), updatedAt: now };
      } else {
        delete map[key];
      }
    }
    this.pendingDraftWrites.clear();
    writeDraftMap(map);
  }

  scheduleDraftPersist(projectId: string, threadId: string, text: string): void {
    const key = threadKey(projectId, threadId);
    this.pendingDraftWrites.set(key, text);
    // Clearing a draft (e.g. on send) commits immediately so a quick kill never resurrects sent text.
    if (!text) {
      this.flushDrafts();
      return;
    }
    if (this.draftSaveTimer !== null) clearTimeout(this.draftSaveTimer);
    this.draftSaveTimer = setTimeout(() => {
      this.draftSaveTimer = null;
      this.flushDrafts();
    }, this.draftDebounceMs);
  }

  clearPersistedDraft(projectId: string, threadId: string): void {
    const key = threadKey(projectId, threadId);
    this.pendingDraftWrites.set(key, '');
    this.flushDrafts();
  }
}
