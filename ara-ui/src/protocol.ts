/**
 * Canonical cross-stack AG-UI / A2UI / Canvas wire-protocol constants.
 *
 * Mirrors `ara-core/src/ara/core/protocol.py` and is verified for parity by
 * `scripts/hygiene-check.py`.
 */

export const ASK_USER_EVENT_NAME = 'ara.ask_user';
export const ASK_USER_RESOLVED_EVENT_NAME = 'ara.ask_user_resolved';
export const NOTICE_EVENT_NAME = 'ara.notice';
export const WAKEUP_EVENT_NAME = 'ara.wakeup';
export const PLUGINS_RELOADED_EVENT_NAME = 'ara.plugins.reloaded';
export const QUEUE_UPDATED_EVENT_NAME = 'ara.queue.updated';
export const STEER_DELIVERED_EVENT_NAME = 'ara.steer.delivered';
export const THREAD_STATUS_EVENT_NAME = 'ara.thread.status';
export const SESSION_UPDATED_EVENT_NAME = 'ara.session.updated';
export const SESSION_DELETED_EVENT_NAME = 'ara.session.deleted';
export const JOURNAL_GAP_EVENT_NAME = 'ara.journal.gap';
export const RUNTIME_SETTINGS_EVENT_NAME = 'ara.runtime.settings';
export const USER_SUBMITTED_EVENT_NAME = 'ara.user.submitted';
export const CANVAS_COMMIT_EVENT_NAME = 'ara.canvas.commit';
export const CANVAS_ACTIVITY_EVENT_NAME = 'ara.canvas.activity';
export const CANVAS_PRESENCE_EVENT_NAME = 'ara.canvas.presence';

export const A2UI_PROTOCOL_VERSION = '1.0' as const;
export const A2UI_ACTIVITY_TYPE = 'a2ui-surface';
export const A2UI_OPERATIONS_KEY = 'a2ui_operations';
export const STATUS_ACTIVITY_TYPE = 'ara.status';
export const STATUS_MESSAGE_ID = 'ara-status';
export const BASIC_CATALOG_ID = 'https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json';
export const ARA_CATALOG_ID = 'https://ara.dev/specification/v1_0/catalogs/ara/catalog.json';

export const MAX_SURFACE_NODES = 1024;
export const MAX_SURFACE_DEPTH = 32;

export const SURFACE_ACTION_PREFIX = '[[ara:surface-action ';
export const SURFACE_ACTION_SUFFIX = ']]';

export const REASONING_EFFORT_LEVELS = [
  'none',
  'minimal',
  'low',
  'medium',
  'high',
  'xhigh',
  'max',
  'adaptive',
] as const;
export const EFFORT_CYCLE = ['low', 'medium', 'high', 'xhigh'] as const;
