"use client";

/**
 * web/app/activity-log/page.tsx
 *
 * M7 — Notifications & Alerts (Feature 107131, User Story 116900).
 *
 * Admin-only compliance review of the system-wide activity trail, filterable
 * by user, action and date range.
 *
 * The admin gate here is UI polish only, exactly like SettingsModal's: the
 * backend re-enforces it with require_role("insightx-admin") on every request
 * (see api/app/modules/notifications/router.py). A non-admin who navigates
 * here directly gets a clear explanation instead of a wall of 403s.
 */

import { useState } from "react";
import useSWR from "swr";
import Link from "next/link";
import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
import { useAuth } from "@/app/component/auth/AuthProvider";
import { hasRole } from "@/lib/utils/roles.utils";
import { get } from "@/lib/utils/fetch.utils";
import { getActivityLog, getActivityLogActions } from "@/config/url.config";
import type {
  ActivityAction,
  ActivityActionsResult,
  ActivityLogEntry,
  ActivityLogListResult,
} from "@/lib/types/interface/features/notification.interface";
import {
  ACTION_TINT,
  actionLabel,
  formatWhen,
  formatDetails,
} from "@/lib/utils/activity.utils";

const PAGE_SIZE = 8;

export default function ActivityLogPage() {
  const { user } = useAuth();
  const isAdmin = hasRole(user.roles, "insightx-admin");

  const [page, setPage] = useState(1);
  const [actionFilter, setActionFilter] = useState<string>("");
  const [userFilter, setUserFilter] = useState<string>("");
  // Bound to <input type="date">, so "YYYY-MM-DD". Widened to cover the whole
  // day before being sent — a bare date would otherwise mean midnight and
  // silently exclude everything that happened on the `to` day itself.
  const [dateFrom, setDateFrom] = useState<string>("");
  const [dateTo, setDateTo] = useState<string>("");

  const { data, error, isLoading } = useSWR<ActivityLogListResult>(
    isAdmin
      ? getActivityLog({
          limit: PAGE_SIZE,
          offset: (page - 1) * PAGE_SIZE,
          action: actionFilter || null,
          // Sign-in/out events live on the Users page now — this view is
          // about what people DID, not who authenticated.
          category: "user",
          userId: userFilter.trim() || null,
          dateFrom: dateFrom ? `${dateFrom}T00:00:00` : null,
          dateTo: dateTo ? `${dateTo}T23:59:59` : null,
        })
      : null,
    get,
    { keepPreviousData: true },
  );

  // Populated from the server so the dropdown can't drift from the backend's
  // ACTIVITY_ACTIONS tuple / CHECK constraint.
  const { data: actionsData } = useSWR<ActivityActionsResult>(
    isAdmin ? getActivityLogActions("user") : null,
    get,
  );

  const entries: ActivityLogEntry[] = data?.items ?? [];
  const total = data?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const hasFilters = !!(actionFilter || userFilter.trim() || dateFrom || dateTo);

  /** Any filter change invalidates the current page number. */
  function applyFilter(fn: () => void) {
    fn();
    setPage(1);
  }

  function clearFilters() {
    setActionFilter("");
    setUserFilter("");
    setDateFrom("");
    setDateTo("");
    setPage(1);
  }

  if (!isAdmin) {
    return (
      <div className="page-inner fade-up">
        <div className="empty-state">
          <div className="es-ic">
            <Icon name="lock" size={22} />
          </div>
          <h3>Administrators only</h3>
          <p>
            The activity log contains tenant-wide audit records, so it&apos;s
            restricted to users with the <b>insightx-admin</b> role. Contact
            your administrator if you need access.
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="page-inner fade-up">
      <div className="between" style={{ marginBottom: 8 }}>
        <div>
          <div className="eyebrow">Compliance</div>
          <h1 className="section-title" style={{ marginTop: 4 }}>
            Activity log
          </h1>
        </div>
        {total > 0 && (
          <span className="pill">{total.toLocaleString()} events</span>
        )}
      </div>
      <p
        className="muted"
        style={{ margin: "0 0 20px", fontSize: 14, maxWidth: 640 }}
      >
        Every query, datasource change, export and share across this
        workspace. Unusual patterns raise a security alert in the notifications
        drawer automatically. Sign-in and sign-out events live on the{" "}
        <Link href="/users?tab=access">Users</Link> page.
      </p>

      {/* ── Filters ── */}
      <div className="card card-pad" style={{ marginBottom: 16 }}>
        <div
          className="row"
          style={{ gap: 10, flexWrap: "wrap", alignItems: "flex-end" }}
        >
          <div className="field" style={{ minWidth: 190 }}>
            <label>Action</label>
            <select
              className="select"
              value={actionFilter}
              onChange={(e) => applyFilter(() => setActionFilter(e.target.value))}
            >
              <option value="">All actions</option>
              {(actionsData?.actions ?? []).map((a: ActivityAction) => (
                <option key={a} value={a}>
                  {actionLabel(a)}
                </option>
              ))}
            </select>
          </div>
          <div className="field" style={{ minWidth: 220 }}>
            <label>User ID</label>
            <input
              className="input"
              placeholder="Keycloak subject…"
              value={userFilter}
              onChange={(e) => applyFilter(() => setUserFilter(e.target.value))}
            />
          </div>
          <div className="field">
            <label>From</label>
            <input
              className="input"
              type="date"
              value={dateFrom}
              onChange={(e) => applyFilter(() => setDateFrom(e.target.value))}
            />
          </div>
          <div className="field">
            <label>To</label>
            <input
              className="input"
              type="date"
              value={dateTo}
              onChange={(e) => applyFilter(() => setDateTo(e.target.value))}
            />
          </div>
          {hasFilters && (
            <button className="btn btn-ghost btn-sm" onClick={clearFilters}>
              <Icon name="x" size={13} /> Clear
            </button>
          )}
        </div>
      </div>

      {/* ── Results ── */}
      {error && (
        <div className="card card-pad" style={{ color: "var(--danger)" }}>
          ⚠ Could not load the activity log.{" "}
          {error instanceof Error ? error.message : ""}
        </div>
      )}

      {!error && isLoading && !data && (
        <div
          className="muted"
          style={{ padding: 20, fontSize: 13, display: "flex", alignItems: "center" }}
        >
          <Spinner size={13} />
          Loading…
        </div>
      )}

      {!error && !isLoading && entries.length === 0 && (
        <div className="empty-state">
          <div className="es-ic">
            <Icon name="history" size={22} />
          </div>
          <h3>{hasFilters ? "No matching activity" : "No activity recorded yet"}</h3>
          <p>
            {hasFilters
              ? "Try widening the date range or clearing the filters."
              : "Actions are recorded as users sign in, run queries, and manage datasources."}
          </p>
        </div>
      )}

      {!error && entries.length > 0 && (
        <>
          <div className="card" style={{ overflow: "hidden" }}>
            <table className="annot-table">
              <thead>
                <tr>
                  <th style={{ width: 170 }}>When</th>
                  <th style={{ width: 170 }}>User</th>
                  <th style={{ width: 160 }}>Action</th>
                  <th>Resource</th>
                  <th style={{ width: 130 }}>IP</th>
                </tr>
              </thead>
              <tbody>
                {entries.map((e) => {
                  const detailText = formatDetails(e.details);
                  return (
                    <tr key={e.id}>
                      <td
                        style={{ fontSize: 12, color: "var(--text-faint)" }}
                        title={e.created_at}
                      >
                        {formatWhen(e.created_at)}
                      </td>
                      <td style={{ fontSize: 12.5 }}>
                        <b>{e.user_name || e.user_id}</b>
                        {e.user_name && (
                          <div
                            className="mono"
                            style={{ fontSize: 10.5, color: "var(--text-faint)" }}
                            title={e.user_id}
                          >
                            {e.user_id}
                          </div>
                        )}
                      </td>
                      <td>
                        <span
                          className={`pill ${ACTION_TINT[e.action] ?? "pill"}`}
                          style={{ fontSize: 10.5 }}
                        >
                          {actionLabel(e.action)}
                        </span>
                      </td>
                      <td style={{ fontSize: 12.5 }}>
                        {e.resource_type && (
                          <span className="mono" style={{ fontSize: 11.5 }}>
                            {e.resource_type}
                            {e.resource_id ? `:${e.resource_id}` : ""}
                          </span>
                        )}
                        {detailText && (
                          <div
                            style={{
                              fontSize: 11.5,
                              color: "var(--text-muted)",
                              marginTop: 2,
                            }}
                          >
                            {detailText}
                          </div>
                        )}
                      </td>
                      <td
                        className="mono"
                        style={{ fontSize: 11.5, color: "var(--text-faint)" }}
                      >
                        {e.ip_address ?? "—"}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          {/* Pagination — mirrors TableBrowserView / SchemaDiscoveryTab so the
              controls behave identically everywhere in the app. */}
          {totalPages > 1 && (
            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                gap: 8,
                padding: 16,
              }}
            >
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => setPage(1)}
                disabled={page === 1}
                aria-label="First page"
              >
                ⟨⟨
              </button>
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                disabled={page === 1}
                aria-label="Previous page"
              >
                ⟨
              </button>
              <span className="faint" style={{ fontSize: 12 }}>
                Page {page} of {totalPages}
              </span>
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                disabled={page === totalPages}
                aria-label="Next page"
              >
                ⟩
              </button>
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => setPage(totalPages)}
                disabled={page === totalPages}
                aria-label="Last page"
              >
                ⟩⟩
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
