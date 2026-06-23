// web/lib/utils/auth-fetch.utils.ts
//
// PURPOSE:
//   Auth-aware fetch() wrapper. This is the transport that the shared fetch core
//   (fetch.utils.ts) builds on.
//   Injects the Keycloak Bearer token into every outgoing request, proactively
//   refreshes the token when it is within 30 seconds of expiry, and redirects
//   to the Keycloak login page when the session is unrecoverable.
//
// WHY NOT useAuth() / useContext()?
//   The fetch helpers in fetch.utils.ts are plain async functions, not React
//   hooks. Hooks can only be called inside React components/hooks, so they
//   cannot be used here. Instead we read the token directly from the Keycloak
//   singleton (getKeycloak()), which is safe because:
//     - It is the same object AuthProvider initialised — no duplication.
//     - updateToken() is the standard keycloak-js API for proactive refresh.
//     - The singleton is created lazily, so importing this module during SSR
//       does not touch any browser API.
//
// USAGE:
//   Imported by fetch.utils.ts as its underlying transport. Call signature is
//   identical to fetch(); callers need no other changes.

import { getKeycloak } from "@/lib/keycloak";

/**
 * Returns a valid Keycloak access token, refreshing it first if it expires
 * within the next 30 seconds. After this call, the returned token is
 * guaranteed to be valid for at least 30 seconds.
 *
 * Returns null when:
 *  - Running on the server (no window object — Next.js SSR)
 *  - Keycloak has not yet completed init() (token is undefined)
 */
async function getValidToken(): Promise<string | null> {
  if (typeof window === "undefined") return null;

  const kc = getKeycloak();

  // token is undefined until keycloak.init() resolves inside AuthProvider
  if (!kc.token) return null;

  try {
    // updateToken(minValidity):
    //   - If the token expires in more than 30 s → no-op, resolves false
    //   - If the token expires within 30 s → exchanges refresh token, resolves true
    //   - Rejects if no refresh token is available or Keycloak is unreachable
    await kc.updateToken(30);
    return kc.token ?? null;
  } catch {
    // Refresh token expired or Keycloak unreachable — force a fresh login.
    // This clears the broken session and starts a new PKCE flow.
    kc.login();
    return null;
  }
}

/**
 * Drop-in replacement for the browser fetch() API.
 * Automatically adds Authorization: Bearer <token> to every request.
 *
 * Behaviour on auth failure:
 *  - If Keycloak returns a refreshed token: request proceeds with fresh token.
 *  - If the server returns 401: the local session is stale; redirects to login.
 *  - If no token is available (SSR, before init): request is sent without auth
 *    (backend dev-mode fallback handles this gracefully).
 */
export async function authFetch(
  input: RequestInfo | URL,
  init?: RequestInit,
): Promise<Response> {
  const token = await getValidToken();

  // Merge the token header with any existing headers from the caller
  const headers = new Headers(init?.headers);
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const response = await fetch(input, { ...init, headers });

  // 401 from the backend means the token was rejected even after our
  // proactive refresh — e.g. the user's session was revoked server-side.
  // Force a login to obtain a fresh session.
  if (response.status === 401 && typeof window !== "undefined") {
    getKeycloak().login();
  }

  return response;
}
