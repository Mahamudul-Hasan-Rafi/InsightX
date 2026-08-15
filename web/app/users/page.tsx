"use client";

/**
 * app/users/page.tsx — M10, Access management.
 *
 * Two tabs over two different questions:
 *
 *   Directory  — who has an account, read live from Keycloak (the source of
 *                truth for identity in this app; there is no `users` table).
 *   Access log — who signed in, when, from where. These rows come from the
 *                SAME `activity_log` table the Activity Log page reads; the
 *                backend splits them by `category` (see ACCESS_ACTIONS in
 *                api/app/db/models/activity_log.py).
 *
 * WHY THE SPLIT: the Activity Log used to carry both, and login/logout traffic
 * drowned out the product actions (queries, reports, data sources, API keys)
 * anyone reviewing it actually cared about. Separating by audience — "what
 * people did" vs "who got in" — makes each list scannable. Nothing changed
 * about what is RECORDED; this is a read-side split only, so historical rows
 * classify correctly and the suspicious-activity rules that key off failed
 * logins are untouched.
 *
 * Read-only by design. Creating users, disabling them and assigning roles all
 * stay in Keycloak's own admin console, which has the audit trail and
 * permission model for those operations — see api/app/modules/users/service.py.
 */

import { useState, useCallback, Suspense } from "react";
import { useSearchParams, useRouter, usePathname } from "next/navigation";
import useSWR from "swr";

import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
import Link from "next/link";
import { useAuth } from "@/app/component/auth/AuthProvider";
import { hasRole } from "@/lib/utils/roles.utils";
import { get } from "@/lib/utils/fetch.utils";
import { getUsers, getActivityLog, getActivityLogActions } from "@/config/url.config";
import {
  ACTION_TINT,
  actionLabel,
  formatWhen,
} from "@/lib/utils/activity.utils";
import type {
  DirectoryListResult,
  ActivityLogListResult,
  ActivityAction,
  ActivityActionsResult,
} from "@/lib/types/interface/features/notification.interface";

const DIRECTORY_PAGE_SIZE = 10;
const ACCESS_LOG_PAGE_SIZE = 8;

type Tab = "directory" | "access";

function UsersPageInner() {
  const { user } = useAuth();
  const isAdmin = hasRole(user.roles, "insightx-admin");

  // Tab lives in the URL so a refresh keeps you where you were and the
  // Activity Log page can link straight to /users?tab=access.
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const tab: Tab = searchParams.get("tab") === "access" ? "access" : "directory";
  const setTab = useCallback(
    (next: Tab) => {
      const qs = next === "access" ? "?tab=access" : "";
      // replace, not push — a tab flip shouldn't cost a Back press to undo.
      router.replace(`${pathname}${qs}`, { scroll: false });
    },
    [pathname, router],
  );

  const [search, setSearch] = useState("");

  // Independent page counters — Directory and Access log are two unrelated
  // queries against different data, so paging one must not disturb the
  // other's position when you flip tabs and come back.
  const [dirPage, setDirPage] = useState(1);
  const [logPage, setLogPage] = useState(1);

  // Access log filters — same shape as activity-log/page.tsx's filter bar so
  // the two audit views behave identically.
  const [logStateFilter, setLogStateFilter] = useState<string>("");
  const [logUserFilter, setLogUserFilter] = useState<string>("");
  const [logDateFrom, setLogDateFrom] = useState<string>("");
  const [logDateTo, setLogDateTo] = useState<string>("");
  const logHasFilters = !!(
    logStateFilter ||
    logUserFilter.trim() ||
    logDateFrom ||
    logDateTo
  );

  /** Any filter change invalidates the current page number. */
  function applyLogFilter(fn: () => void) {
    fn();
    setLogPage(1);
  }

  function clearLogFilters() {
    setLogStateFilter("");
    setLogUserFilter("");
    setLogDateFrom("");
    setLogDateTo("");
    setLogPage(1);
  }

  const { data: dirData, error: dirError, isLoading: dirLoading } =
    useSWR<DirectoryListResult>(
      isAdmin && tab === "directory"
        ? getUsers({
            search: search.trim() || null,
            limit: DIRECTORY_PAGE_SIZE,
            offset: (dirPage - 1) * DIRECTORY_PAGE_SIZE,
          })
        : null,
      get,
      { keepPreviousData: true },
    );

  const { data: logData, error: logError, isLoading: logLoading } =
    useSWR<ActivityLogListResult>(
      isAdmin && tab === "access"
        ? getActivityLog({
            limit: ACCESS_LOG_PAGE_SIZE,
            offset: (logPage - 1) * ACCESS_LOG_PAGE_SIZE,
            category: "access",
            action: logStateFilter || null,
            userId: logUserFilter.trim() || null,
            // Widened to cover the whole day before being sent — a bare date
            // would otherwise mean midnight and silently exclude everything
            // that happened on the `to` day itself. Mirrors activity-log/page.tsx.
            dateFrom: logDateFrom ? `${logDateFrom}T00:00:00` : null,
            dateTo: logDateTo ? `${logDateTo}T23:59:59` : null,
          })
        : null,
      get,
      { keepPreviousData: true },
    );

  // Populated from the server so the dropdown can't drift from the backend's
  // ACCESS_ACTIONS tuple / CHECK constraint.
  const { data: logActionsData } = useSWR<ActivityActionsResult>(
    isAdmin && tab === "access" ? getActivityLogActions("access") : null,
    get,
  );

  const dirTotalPages = Math.max(1, Math.ceil((dirData?.total ?? 0) / DIRECTORY_PAGE_SIZE));
  const logTotalPages = Math.max(1, Math.ceil((logData?.total ?? 0) / ACCESS_LOG_PAGE_SIZE));

  if (!isAdmin) {
    return (
      <div className="page-inner fade-up">
        <div className="empty-state">
          <div className="es-ic">
            <Icon name="lock" size={22} />
          </div>
          <h3>Administrators only</h3>
          <p>
            Access management lists every account in this workspace and their
            sign-in history, so it&apos;s restricted to users with the{" "}
            <b>insightx-admin</b> role.
          </p>
        </div>
      </div>
    );
  }

  const users = dirData?.items ?? [];
  const entries = logData?.items ?? [];

  return (
    <div className="page-inner fade-up">
      <div className="between" style={{ marginBottom: 8 }}>
        <div>
          <div className="eyebrow">Access management</div>
          <h1 className="section-title" style={{ marginTop: 4 }}>
            Users
          </h1>
        </div>
      </div>
      <p
        className="muted"
        style={{ margin: "0 0 20px", fontSize: 14, maxWidth: 640 }}
      >
        Accounts and sign-in history for this workspace. What people{" "}
        <i>did</i> once signed in — queries, reports, data sources — is on the{" "}
        <Link href="/activity-log">Activity log</Link> page.
      </p>

      <div className="tabs" style={{ marginBottom: 16 }}>
        <button
          className={"tab" + (tab === "directory" ? " active" : "")}
          onClick={() => setTab("directory")}
        >
          Directory
        </button>
        <button
          className={"tab" + (tab === "access" ? " active" : "")}
          onClick={() => setTab("access")}
        >
          Access log
        </button>
      </div>

      {/* ───────────────────────── Directory ───────────────────────── */}
      {tab === "directory" && (
        <>
          <div className="row" style={{ marginBottom: 16, gap: 10 }}>
            <div
              className="input"
              style={{
                display: "flex",
                alignItems: "center",
                gap: 8,
                maxWidth: 280,
                padding: "8px 12px",
              }}
            >
              <Icon name="search" size={15} style={{ color: "var(--text-faint)" }} />
              <input
                style={{
                  border: "none",
                  outline: "none",
                  background: "none",
                  flex: 1,
                  fontFamily: "inherit",
                  fontSize: 13.5,
                  color: "var(--text)",
                }}
                placeholder="Search users…"
                value={search}
                onChange={(e) => {
                  setSearch(e.target.value);
                  setDirPage(1);
                }}
              />
            </div>
          </div>

          {dirError && (
            <div className="card card-pad" style={{ color: "var(--danger)" }}>
              ⚠ Could not load the user directory.
            </div>
          )}

          {/* Keycloak absent/unreachable is a CONFIGURATION state, not an
              empty realm — saying "no users" there would be a confidently
              wrong answer, so the backend sends a reason and we show it. */}
          {!dirError && dirData && !dirData.directory_available && (
            <div className="empty-state">
              <div className="es-ic">
                <Icon name="plug" size={22} />
              </div>
              <h3>Directory unavailable</h3>
              <p>{dirData.unavailable_reason}</p>
            </div>
          )}

          {!dirError && dirLoading && !dirData && (
            <div
              className="muted"
              style={{ padding: 20, fontSize: 13, display: "flex", alignItems: "center" }}
            >
              <Spinner size={13} />
              Loading…
            </div>
          )}

          {!dirError &&
            dirData?.directory_available &&
            users.length === 0 && (
              <div className="empty-state">
                <div className="es-ic">
                  <Icon name="users" size={22} />
                </div>
                <h3>{search ? "No matching users" : "No users yet"}</h3>
                <p>
                  {search
                    ? "Try a different name, username or email."
                    : "Accounts are created in Keycloak; they appear here automatically."}
                </p>
              </div>
            )}

          {!dirError && users.length > 0 && (
            <div className="card" style={{ overflow: "hidden" }}>
              <table className="annot-table">
                <thead>
                  <tr>
                    <th style={{ width: 200 }}>User</th>
                    <th style={{ width: 230 }}>Email</th>
                    <th style={{ width: 120 }}>Status</th>
                    <th style={{ width: 170 }}>Created</th>
                  </tr>
                </thead>
                <tbody>
                  {users.map((u) => {
                    const fullName = [u.first_name, u.last_name]
                      .filter(Boolean)
                      .join(" ");
                    return (
                      <tr key={u.id}>
                        <td>
                          <div style={{ fontWeight: 600 }}>
                            {fullName || u.username}
                          </div>
                          {fullName && (
                            <div className="mono" style={{ fontSize: 12, color: "var(--text-faint)" }}>
                              {u.username}
                            </div>
                          )}
                        </td>
                        <td>{u.email ?? "—"}</td>
                        <td>
                          <span className={u.enabled ? "pill pill-green" : "pill pill-red"}>
                            {u.enabled ? "Active" : "Disabled"}
                          </span>
                        </td>
                        <td>{formatWhen(u.created_at)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}

          {/* Pagination — mirrors activity-log/page.tsx so the controls
              behave identically everywhere in the app. */}
          {!dirError && dirTotalPages > 1 && (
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
                onClick={() => setDirPage(1)}
                disabled={dirPage === 1}
                aria-label="First page"
              >
                ⟨⟨
              </button>
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => setDirPage((p) => Math.max(1, p - 1))}
                disabled={dirPage === 1}
                aria-label="Previous page"
              >
                ⟨
              </button>
              <span className="faint" style={{ fontSize: 12 }}>
                Page {dirPage} of {dirTotalPages}
              </span>
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => setDirPage((p) => Math.min(dirTotalPages, p + 1))}
                disabled={dirPage === dirTotalPages}
                aria-label="Next page"
              >
                ⟩
              </button>
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => setDirPage(dirTotalPages)}
                disabled={dirPage === dirTotalPages}
                aria-label="Last page"
              >
                ⟩⟩
              </button>
            </div>
          )}

          <p
            className="muted"
            style={{ marginTop: 14, fontSize: 12.5, maxWidth: 640 }}
          >
            This list is read-only. Create accounts, disable them and assign
            roles in Keycloak&apos;s admin console — it owns identity for this
            application.
          </p>
        </>
      )}

      {/* ───────────────────────── Access log ───────────────────────── */}
      {tab === "access" && (
        <>
          {/* Filters — mirrors activity-log/page.tsx's filter bar. */}
          <div className="card card-pad" style={{ marginBottom: 16 }}>
            <div
              className="row"
              style={{ gap: 10, flexWrap: "wrap", alignItems: "flex-end" }}
            >
              <div className="field" style={{ minWidth: 190 }}>
                <label>Event</label>
                <select
                  className="select"
                  value={logStateFilter}
                  onChange={(e) =>
                    applyLogFilter(() => setLogStateFilter(e.target.value))
                  }
                >
                  <option value="">All events</option>
                  {(logActionsData?.actions ?? []).map((a: ActivityAction) => (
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
                  value={logUserFilter}
                  onChange={(e) =>
                    applyLogFilter(() => setLogUserFilter(e.target.value))
                  }
                />
              </div>
              <div className="field">
                <label>From</label>
                <input
                  className="input"
                  type="date"
                  value={logDateFrom}
                  onChange={(e) =>
                    applyLogFilter(() => setLogDateFrom(e.target.value))
                  }
                />
              </div>
              <div className="field">
                <label>To</label>
                <input
                  className="input"
                  type="date"
                  value={logDateTo}
                  onChange={(e) =>
                    applyLogFilter(() => setLogDateTo(e.target.value))
                  }
                />
              </div>
              {logHasFilters && (
                <button className="btn btn-ghost btn-sm" onClick={clearLogFilters}>
                  <Icon name="x" size={13} /> Clear
                </button>
              )}
            </div>
          </div>

          {logError && (
            <div className="card card-pad" style={{ color: "var(--danger)" }}>
              ⚠ Could not load the access log.
            </div>
          )}

          {!logError && logLoading && !logData && (
            <div
              className="muted"
              style={{ padding: 20, fontSize: 13, display: "flex", alignItems: "center" }}
            >
              <Spinner size={13} />
              Loading…
            </div>
          )}

          {!logError && !logLoading && entries.length === 0 && (
            <div className="empty-state">
              <div className="es-ic">
                <Icon name="history" size={22} />
              </div>
              <h3>
                {logHasFilters
                  ? "No matching sign-in activity"
                  : "No sign-in activity recorded yet"}
              </h3>
              <p>
                {logHasFilters
                  ? "Try widening the date range or clearing the filters."
                  : "Sign-ins, sign-outs and failed authentication attempts appear here as they happen."}
              </p>
            </div>
          )}

          {!logError && entries.length > 0 && (
            <div className="card" style={{ overflow: "hidden" }}>
              <table className="annot-table">
                <thead>
                  <tr>
                    <th style={{ width: 170 }}>When</th>
                    <th style={{ width: 220 }}>User</th>
                    <th style={{ width: 160 }}>Event</th>
                    <th style={{ width: 130 }}>IP</th>
                  </tr>
                </thead>
                <tbody>
                  {entries.map((e) => (
                    <tr key={e.id}>
                      <td>{formatWhen(e.created_at)}</td>
                      <td>
                        <div style={{ fontWeight: 600 }}>
                          {e.user_name ?? "—"}
                        </div>
                        <div className="mono" style={{ fontSize: 12, color: "var(--text-faint)" }}>
                          {e.user_id}
                        </div>
                      </td>
                      <td>
                        <span className={`pill ${ACTION_TINT[e.action] ?? "pill"}`}>
                          {actionLabel(e.action)}
                        </span>
                      </td>
                      <td className="mono">{e.ip_address ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {/* Pagination — mirrors activity-log/page.tsx. */}
          {!logError && logTotalPages > 1 && (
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
                onClick={() => setLogPage(1)}
                disabled={logPage === 1}
                aria-label="First page"
              >
                ⟨⟨
              </button>
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => setLogPage((p) => Math.max(1, p - 1))}
                disabled={logPage === 1}
                aria-label="Previous page"
              >
                ⟨
              </button>
              <span className="faint" style={{ fontSize: 12 }}>
                Page {logPage} of {logTotalPages}
              </span>
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => setLogPage((p) => Math.min(logTotalPages, p + 1))}
                disabled={logPage === logTotalPages}
                aria-label="Next page"
              >
                ⟩
              </button>
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => setLogPage(logTotalPages)}
                disabled={logPage === logTotalPages}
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

export default function UsersPage() {
  // useSearchParams() requires a Suspense boundary in the App Router — same
  // shape as web/app/datasource/page.tsx and web/app/insight/page.tsx.
  return (
    <Suspense fallback={<div className="page-inner" />}>
      <UsersPageInner />
    </Suspense>
  );
}
