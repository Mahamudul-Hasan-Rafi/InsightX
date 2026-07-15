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

function refreshAccessToken(): Promise<boolean> {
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

export async function authFetch(
  input: RequestInfo | URL,
  init?: RequestInit,
): Promise<Response> {
  let response = await fetch(input, {
    ...init,
    credentials: 'include',
  });

  if (response.status === 401 && typeof window !== 'undefined') {
    const refreshed = await refreshAccessToken();
    if (refreshed) {
      response = await fetch(input, { ...init, credentials: 'include' });
    }
    if (response.status === 401) {
      window.location.href = getAuthLogin;
    }
  }

  return response;
}
