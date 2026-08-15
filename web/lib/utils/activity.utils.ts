/**
 * lib/utils/activity.utils.ts
 *
 * Presentation helpers shared by the two views over `activity_log`:
 *   /activity-log      — what people DID (queries, reports, data sources, keys)
 *   /users?tab=access  — who signed in, when, from where
 *
 * One table, split on read by the backend's `category` filter (see
 * ACCESS_ACTIONS in api/app/db/models/activity_log.py). These helpers were
 * extracted rather than copied so the two pages can't drift into tinting or
 * labelling the same action differently — which is exactly the sort of thing
 * that makes an audit trail hard to trust.
 */

/**
 * Per-action presentation. Security-relevant actions get danger/warning
 * tints so a reviewer can scan the column rather than read every row.
 */
export const ACTION_TINT: Record<string, string> = {
  login: "pill-green",
  login_failed: "pill-red",
  logout: "pill",
  query_executed: "pill-blue",
  datasource_created: "pill-green",
  // Repointing a connection is not destructive, but it silently changes what
  // every downstream query reads — worth standing out from a plain create.
  datasource_updated: "pill-amber",
  datasource_deleted: "pill-red",
  insight_created: "pill-green",
  insight_shared: "pill-amber",
  export_downloaded: "pill-amber",
};

/** snake_case action → "Sentence case" label, so no second list to maintain. */
export function actionLabel(action: string): string {
  const spaced = action.replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

export function formatWhen(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

/** Compact one-line rendering of the free-form JSONB details column. */
export function formatDetails(details: Record<string, unknown> | null): string {
  if (!details) return "";
  return Object.entries(details)
    .filter(([, v]) => v !== null && v !== undefined && v !== "")
    .map(([k, v]) => `${k.replace(/_/g, " ")}: ${String(v)}`)
    .join(" · ");
}
