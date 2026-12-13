import type { SessionSummary } from '../types';

export class ProjectSessionState {
  listRequests = new Map<string, number>();
  pendingSessionCreates = new Map<string, SessionSummary>();
  pendingCreatePromises = new Map<string, Promise<void>>();
  localFallbackSessions = new Map<string, SessionSummary>();
  projectSessions = $state<Record<string, SessionSummary[]>>({});
  sessionsLoading = $state(false);
}
