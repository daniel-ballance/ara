import type { ToolConfirmationPayload } from './canvas';
import type { PermissionMode, ReasoningEffort } from './settings';
import type { A2UIActionMessage } from './surface';

interface SurfaceTarget {
  instanceId: string;
  surfaceId: string;
  dataModel?: Record<string, unknown>;
}

export interface DirectSurfaceAction extends SurfaceTarget {
  actionId: string;
  sourceComponentId?: string;
  payload?: Record<string, unknown>;
  viewId?: string;
  startRun?: boolean;
}

export interface ThreadSurfaceAction extends SurfaceTarget {
  action: A2UIActionMessage['action'];
  model?: string;
  reasoningEffort?: ReasoningEffort;
  permissionMode?: PermissionMode;
}

/** A confirmation redeems the server's frozen arguments. Only copy identity and routing fields. */
export function buildSurfaceAction(
  input: DirectSurfaceAction | ThreadSurfaceAction,
  approval?: ToolConfirmationPayload,
) {
  if (!approval) return input;
  const identity = {
    instanceId: input.instanceId,
    surfaceId: input.surfaceId,
    confirmed: true,
    confirmationToken: approval.confirmationToken,
    planDigest: approval.planDigest ?? undefined,
  };
  if ('action' in input) {
    const { name, surfaceId, sourceComponentId, timestamp } = input.action;
    return { ...identity, action: { name, surfaceId, sourceComponentId, timestamp, context: {} }, payload: {} };
  }
  return {
    ...identity, actionId: input.actionId, sourceComponentId: input.sourceComponentId,
    viewId: input.viewId, startRun: input.startRun,
  };
}

type SurfaceActionResult =
  | { kind: 'success'; message?: string; dataModel?: Record<string, unknown> }
  | { kind: 'confirmation'; confirmation: ToolConfirmationPayload }
  | { kind: 'failure'; message: string; code?: string };

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function text(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0;
}

function isConfirmation(value: unknown): value is ToolConfirmationPayload {
  return record(value) && text(value.confirmationToken) && text(value.tool) && text(value.server)
    && record(value.args) && typeof value.destructive === 'boolean' && typeof value.trustedTemplate === 'boolean'
    && (value.title == null || typeof value.title === 'string')
    && (value.reason == null || typeof value.reason === 'string')
    && (value.planDigest == null || text(value.planDigest))
    && (value.preview == null || record(value.preview))
    && (value.expiresAt == null || (text(value.expiresAt) && Number.isFinite(Date.parse(value.expiresAt))));
}

/** Decode successful HTTP/IPC responses. A redemption can never issue a second dialog. */
export function decodeSurfaceAction(
  response: unknown, request: ReturnType<typeof buildSurfaceAction>,
): SurfaceActionResult {
  const invalid = { kind: 'failure', message: 'Invalid surface action response.' } as const;
  if (!record(response) || (response.instanceId != null && response.instanceId !== request.instanceId)) {
    return invalid;
  }
  if (response.code === 'confirmation_required') {
    if ('confirmed' in request) {
      return { kind: 'failure', message: 'Confirmation is stale. Select the action again.' };
    }
    if (response.ok !== false || !isConfirmation(response.confirmation)) return invalid;
    return { kind: 'confirmation', confirmation: response.confirmation };
  }
  if (response.ok === true && response.confirmation == null) {
    if (response.dataModel != null && !record(response.dataModel)) return invalid;
    return {
      kind: 'success',
      message: text(response.message) ? response.message : undefined,
      dataModel: response.dataModel ?? undefined,
    };
  }
  if (response.ok !== false) return invalid;
  return {
    kind: 'failure',
    code: text(response.code) ? response.code : undefined,
    message: [response.detail, response.error, response.message, response.code].find(text) ?? 'Surface action failed.',
  };
}
