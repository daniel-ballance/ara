import type { SwipeState } from './threadSwipe';

// Shared across desktop and mobile SidebarRail instances so rotating across
// the 60rem breakpoint never leaves one instance with an empty search box over
// a server-filtered list (ipads F-3).
export const railState = $state({ searchQuery: '', scopeProjectId: null as string | null, settledVisibleCount: 10, swipe: null as SwipeState | null });

export function resetSidebarSearchQuery() {
  railState.searchQuery = '';
}

export function getSidebarSearchQuery(): string {
  return railState.searchQuery;
}

// The Snoozed and Settled shelves start folded; the choice is shared by both instances
// and remembered across reloads.
export type Shelf = 'working' | 'snoozed' | 'settled';
const SHELF_STORAGE_PREFIX = 'ara.web.sidebar.shelf.';
const SETTLED_PAGE_INITIAL = 10;
export const SETTLED_PAGE_STEP = 25;

function readShelfExpanded(shelf: Shelf): boolean {
  // Working stays open unless folded by hand: it is what the agents are doing right now.
  const fallback = shelf === 'working';
  try {
    const raw = localStorage.getItem(SHELF_STORAGE_PREFIX + shelf);
    return raw === null ? fallback : raw === 'true';
  } catch {
    return fallback;
  }
}

export const shelfExpanded = $state<Record<Shelf, boolean>>({
  working: readShelfExpanded('working'),
  snoozed: readShelfExpanded('snoozed'),
  settled: readShelfExpanded('settled'),
});
export function toggleShelf(shelf: Shelf) {
  const next = !shelfExpanded[shelf];
  shelfExpanded[shelf] = next;
  if (shelf === 'settled') railState.settledVisibleCount = SETTLED_PAGE_INITIAL;
  try {
    localStorage.setItem(SHELF_STORAGE_PREFIX + shelf, String(next));
  } catch {
    // ignore
  }
}
