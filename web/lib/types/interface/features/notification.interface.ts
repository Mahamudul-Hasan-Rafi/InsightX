// M7 — Notifications & Alerts (Feature 107131).
// Mirrors api/app/modules/notifications/schemas.py — keep the two in sync.

/** Mirrors NOTIFICATION_TYPES in api/app/db/models/notification.py. */
export type NotificationType =
  | 'schema_drift'
  | 'insight_ready'
  | 'insight_failed'
  | 'security_alert';

export interface AppNotification {
  id: string;
  type: NotificationType;
  title: string;
  message: string | null;
  /**
   * Per-type deep-link context. Shape varies by `type` — see
   * notificationHref() in web/app/component/modal/Modals.tsx, which is the
   * single place that reads these keys:
   *   schema_drift   → { datasource_id, datasource_name, schema_name, deviation_count }
   *   insight_ready  → { conversation_id, message_id, elapsed_seconds }
   *   insight_failed → { conversation_id, elapsed_seconds }
   *   security_alert → { rule, subject, ...rule-specific evidence }
   */
  payload: Record<string, unknown> | null;
  is_read: boolean;
  /** True when this is a tenant-wide broadcast to admins rather than a personal row. */
  is_broadcast: boolean;
  created_at: string;
}

export interface NotificationListResult {
  items: AppNotification[];
  total: number;
  /** Unread across the WHOLE feed, not just this page — drives the sidebar badge. */
  unread: number;
  limit: number;
  offset: number;
}

export interface UnreadCountResult {
  unread: number;
}

export interface MarkReadResult {
  updated: number;
  unread: number;
}

// ─────────────────────────────────────────────────────────────────────────────
// Activity log (Story 116900) — admin-only compliance review
// ─────────────────────────────────────────────────────────────────────────────

/** Mirrors ACTIVITY_ACTIONS in api/app/db/models/activity_log.py. */
export type ActivityAction =
  | 'login'
  | 'login_failed'
  | 'logout'
  | 'query_executed'
  | 'datasource_created'
  | 'datasource_updated'
  | 'datasource_deleted'
  | 'insight_created'
  | 'insight_shared'
  | 'export_downloaded';

export interface ActivityLogEntry {
  id: string;
  user_id: string;
  user_name: string | null;
  action: ActivityAction;
  resource_type: string | null;
  resource_id: string | null;
  ip_address: string | null;
  details: Record<string, unknown> | null;
  created_at: string;
}

export interface ActivityLogListResult {
  items: ActivityLogEntry[];
  total: number;
  limit: number;
  offset: number;
}

export interface ActivityActionsResult {
  actions: ActivityAction[];
}

/**
 * Which audience an activity row belongs to. The backend keeps ONE
 * activity_log table and splits it on read — see ACCESS_ACTIONS in
 * api/app/db/models/activity_log.py.
 */
export type ActivityCategory = 'user' | 'access' | 'all';

// ─────────────────────────────────────────────────────────────────────────────
// User directory (M10) — mirrors api/app/modules/users/schemas.py
// ─────────────────────────────────────────────────────────────────────────────

export interface DirectoryUser {
  id: string;
  username: string;
  email: string | null;
  first_name: string | null;
  last_name: string | null;
  enabled: boolean;
  created_at: string | null;
}

export interface DirectoryListResult {
  items: DirectoryUser[];
  total: number;
  /** False when Keycloak isn't configured or is unreachable. */
  directory_available: boolean;
  unavailable_reason: string | null;
}
