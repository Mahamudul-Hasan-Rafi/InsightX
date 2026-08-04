// lib/utils/public-paths.ts
//
// The routes that must render WITHOUT authentication and WITHOUT the app chrome
// (Sidebar/Topbar). One central list, imported by every consumer, so adding a
// new public path is a one-file edit.
//
// M6 — Export Insight (Feature 107130): /share/{token} and /embed/{token} host
// the shareable report link and the embed widget respectively. Both must be
// reachable by viewers with no InsightX account (Story 115259) — meaning
// AuthProvider must NOT redirect them to Keycloak on the missing session, and
// AppShell must NOT wrap them in the authenticated chrome.
//
// SECURITY NOTE — read before editing this list.
// This constant is the single decision that turns off authentication redirects
// for a URL prefix. Add a page here and it becomes viewable by anyone in the
// world. Never add a prefix that also contains authenticated routes (e.g. never
// `/api/` or `/insight/`), or that could be tricked by a same-origin redirect
// on the backend into serving privileged data. The backend enforces its own
// authorisation independently — this file just tells the FRONTEND not to force
// a login flow.

export const PUBLIC_PATH_PREFIXES = ["/share/", "/embed/"] as const;

/**
 * True when `pathname` lives under one of the {@link PUBLIC_PATH_PREFIXES}.
 * `pathname` is nullable to accept `usePathname()`'s return type directly.
 */
export function isPublicPath(pathname: string | null | undefined): boolean {
  if (!pathname) return false;
  return PUBLIC_PATH_PREFIXES.some((prefix) => pathname.startsWith(prefix));
}
