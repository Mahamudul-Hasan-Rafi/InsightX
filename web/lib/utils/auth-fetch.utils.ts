// web/lib/utils/auth-fetch.utils.ts
//
// Auth-aware fetch() wrapper for the BFF cookie flow.
//
// With BFF, tokens live exclusively in HttpOnly cookies set by the backend.
// The browser sends them automatically on every same-site request; all this
// wrapper needs to do is add `credentials: 'include'` so the browser attaches
// those cookies on cross-origin calls to the backend (both ports are localhost,
// so cookies are same-site and SameSite=Lax allows this).
//
// On 401: try a silent refresh first (POST /api/auth/refresh — exchanges the
// longer-lived refresh_token cookie for a fresh access_token), then retry the
// original request once. Only redirect to the BFF login if the refresh ALSO
// fails (refresh_token itself expired/revoked).
//
// WHY THIS MATTERS: access tokens are short-lived (Keycloak's default is a
// few minutes). Without a silent-refresh attempt, ANY background request that
// happens to fire after the access token expires — e.g. SWR's periodic/
// on-focus revalidation of the Sidebar's conversation list — hard-redirects
// the whole app to login, even though the user's session (refresh_token) is
// still perfectly valid.
//
// Concurrent 401s are de-duplicated: multiple in-flight requests that all
// hit 401 at once share a single /api/auth/refresh call rather than each
// firing their own.

import { getAuthLogin, postAuthRefresh } from '@/config/url.config';

let refreshPromise: Promise<boolean> | null = null;

/**
 * Exported so AuthProvider's own /me check can share THIS promise rather than
 * firing a second, competing refresh. The module-level `refreshPromise` is the
 * whole point: every 401 in flight — from authFetch or from AuthProvider —
 * collapses onto one POST /api/auth/refresh, so Keycloak sees a single
 * refresh-token rotation instead of several racing ones (a rotated token
 * invalidates its predecessor, so racing refreshes can log the user out).
 */
export function refreshAccessToken(): Promise<boolean> {
  if (!refreshPromise) {
    refreshPromise = fetch(postAuthRefresh, { method: 'POST', credentials: 'include' })
      .then((res) => res.ok)
      .catch(() => false)
      .finally(() => {
        refreshPromise = null;
      });
  }
  return refreshPromise;
}

// Bounded via AbortController — without this, a stalled request (observed
// specifically under `docker compose`, never under `npm run dev` + local
// uvicorn — Docker Desktop's port-forwarding layer can leave a
// refresh-interrupted connection stuck rather than cleanly closing it) never
// resolves OR rejects. Since every get/post/put/patch/del in fetch.utils.ts
// routes through authFetch, one stuck call can exhaust the browser's small
// per-origin HTTP/1.1 connection pool and starve every other request to the
// same origin — including Next's own client-router navigation fetches. This
// was the root cause of a reported bug where switching tabs inside
// /datasource (Tables/Schema Discovery/Schema Drift) froze completely after
// a refresh, with no console error, only under Docker. Same pattern as the
// timeout already added to AuthProvider.tsx's /me check.
const REQUEST_TIMEOUT_MS = 20_000;

// Some endpoints are legitimately long-running and must be able to opt out of
// the default ceiling. Knowledge-graph discovery is the motivating case: it
// embeds every annotated column, generates candidates, then value-verifies each
// one against the live database — measured at ~40s for a 76-column schema and
// several minutes for a 207-column one. Under the flat 20s limit the browser
// aborted every run with "signal is aborted without reason" while the backend
// carried on and completed normally, so the work succeeded but the UI always
// reported failure.
//
// Callers pass this through `post(url, body, { timeoutMs })`. Keep overrides
// rare and deliberate: a long request still occupies one of the browser's ~6
// per-origin HTTP/1.1 connections for its whole duration, which is the
// starvation the default ceiling exists to bound.
async function fetchWithTimeout(
  input: RequestInfo | URL,
  init: RequestInit | undefined,
  timeoutMs: number = REQUEST_TIMEOUT_MS,
): Promise<Response> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(input, { ...init, credentials: 'include', signal: controller.signal });
  } finally {
    clearTimeout(timeout);
  }
}

export async function authFetch(
  input: RequestInfo | URL,
  init?: RequestInit,
  timeoutMs?: number,
): Promise<Response> {
  let response = await fetchWithTimeout(input, init, timeoutMs);

  if (response.status === 401 && typeof window !== 'undefined') {
    const refreshed = await refreshAccessToken();
    if (refreshed) {
      response = await fetchWithTimeout(input, init, timeoutMs);
    }
    if (response.status === 401) {
      window.location.href = getAuthLogin;
    }
  }

  return response;
}
