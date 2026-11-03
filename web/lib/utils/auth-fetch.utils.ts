// web/lib/utils/auth-fetch.utils.ts
//
// Auth-aware fetch() wrapper for the BFF cookie flow.
//
// With BFF, the browser holds only an opaque HttpOnly session cookie
// (`insightx_session`); the Keycloak tokens themselves stay on the server.
// The browser sends the cookie automatically on every same-site request; all
// this wrapper needs to do is add `credentials: 'include'` so the browser
// attaches it on cross-origin calls to the backend (both ports are on the
// same host, so the cookie is same-site and SameSite=Lax allows this).
//
// On 401: try a silent refresh first (POST /api/auth/refresh — the backend
// rotates the session's tokens using its stored refresh_token), then retry the
// original request once. Only redirect to the BFF login if the refresh ALSO
// fails (refresh_token itself expired/revoked) — and never in a loop (see the
// guard below).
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

// ---------------------------------------------------------------------------
// Login-redirect loop guard
// ---------------------------------------------------------------------------
//
// Every "you're signed out" path in the app ends in a full-page redirect to
// the BFF login, and Keycloak answers that INSTANTLY — no login form — while
// its own SSO session is still alive. So if anything after sign-in keeps
// answering 401 (the reported case: a user with many per-table roles whose
// access_token cookie was too large, >4 KB, so the browser silently dropped
// it), the tab bounces app → Keycloak → app forever, with no error anywhere.
//
// The backend root cause is fixed (tokens now live server-side behind a
// fixed-size session cookie — see api/app/core/session_store.py), but this
// guard makes sure ANY future cause degrades into a visible error instead of
// a silent infinite loop.
//
// Mechanism: each automatic redirect records a timestamp in sessionStorage
// (per-tab, and it survives the round trip through Keycloak because the tab
// returns to the same origin). If LOGIN_REDIRECT_MAX redirects already
// happened within LOGIN_REDIRECT_WINDOW_MS, the next one is refused and the
// caller shows an error instead. The counter is deliberately NOT reset when
// /me succeeds: a loop where /me succeeds but every other call 401s would
// otherwise reset it every lap and never trip. Old entries simply age out.
//
// Two allowed redirects tolerate one genuine hiccup (e.g. a stale session
// right after a deploy). A real person typing a password takes far longer
// than a loop lap, so a legitimate sign-in never trips this.
const LOGIN_REDIRECT_GUARD_KEY = 'insightx.auth.loginRedirects';
const LOGIN_REDIRECT_WINDOW_MS = 60_000;
const LOGIN_REDIRECT_MAX = 2;

/** Redirect timestamps still inside the window. [] if storage is unavailable. */
function recentLoginRedirects(now: number): number[] {
  try {
    const raw = window.sessionStorage.getItem(LOGIN_REDIRECT_GUARD_KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : [];
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (t): t is number => typeof t === 'number' && now - t < LOGIN_REDIRECT_WINDOW_MS,
    );
  } catch {
    // Private mode / blocked storage / corrupt value — run without the guard
    // (the pre-guard behaviour) rather than block sign-in.
    return [];
  }
}

/**
 * Send the browser to the BFF login — unless that would continue a redirect
 * loop. Returns `false` when the guard refused; the caller must then surface
 * an error, since nothing else will happen.
 */
export function redirectToLogin(): boolean {
  const now = Date.now();
  const recent = recentLoginRedirects(now);
  if (recent.length >= LOGIN_REDIRECT_MAX) {
    console.error(
      `[auth] Stopped a login redirect loop: ${recent.length} sign-in redirects in the last ` +
        `${LOGIN_REDIRECT_WINDOW_MS / 1000}s and the session still isn't valid.`,
    );
    return false;
  }
  try {
    window.sessionStorage.setItem(LOGIN_REDIRECT_GUARD_KEY, JSON.stringify([...recent, now]));
  } catch {
    // Storage unavailable — redirect anyway, just unguarded.
  }
  window.location.href = getAuthLogin;
  return true;
}

/**
 * Forget recorded redirects. Call before a redirect the USER explicitly asked
 * for ("Try again", "Sign out"), so a deliberate action is never blocked by
 * the automatic-redirect history.
 */
export function resetLoginRedirectGuard(): void {
  try {
    window.sessionStorage.removeItem(LOGIN_REDIRECT_GUARD_KEY);
  } catch {
    // Nothing to reset if storage is unavailable.
  }
}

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
  } catch (err) {
    // Our own timer fired. The browser's own wording for this is "signal is
    // aborted without reason", which every page used to show verbatim and
    // which tells the user nothing. Replace it with what actually happened.
    // Note the ceiling includes time the request spent QUEUED in the browser
    // (it allows only ~6 concurrent requests per server), not just time the
    // server spent working on it.
    if (controller.signal.aborted) {
      throw new Error(
        `The server didn't respond within ${Math.round(timeoutMs / 1000)} seconds. ` +
          `It may be busy; please try again.`,
      );
    }
    throw err;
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
    // If the loop guard refuses, the 401 is simply returned to the caller,
    // which already has to handle a failed request.
    if (response.status === 401) {
      redirectToLogin();
    }
  }

  return response;
}
