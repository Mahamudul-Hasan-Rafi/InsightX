// web/lib/utils/route-access.utils.ts
//
// PURPOSE:
//   Which feature role a URL requires, and where to send a user who lands on
//   "/". Page-level access control for the frontend.
//
// WHY THIS EXISTS
//   The Sidebar used to be the only thing reading `feat:{feature}:view`
//   roles — it hid nav items the user lacked, but the pages themselves were
//   never checked. Typing /insight into the address bar opened the page
//   regardless, and "/" redirected everyone to /insight unconditionally, even
//   users without feat:insight:view.
//
// SINGLE SOURCE OF TRUTH
//   The route → feature mapping is derived from NAV (lib/dummy-data.ts — the
//   live sidebar config despite the file name), so a page is guarded by
//   exactly the role that shows its nav item. Adding a nav item with a
//   `feature` automatically guards its route; there is no second list to
//   forget to update.
//
//   Routes NOT in NAV are ungated here: /activity-log does its own
//   insightx-admin check in-page, /viz-demo is a static component demo, and
//   /share + /embed are public (lib/utils/public-paths.ts).
//
// SECURITY NOTE
//   Like roles.utils.ts this is a UX layer: it stops the UI from rendering a
//   page (and firing that page's API calls) for a user who shouldn't be
//   there. The backend authorises every API request independently and must
//   stay the real boundary.

import { NAV } from "@/lib/dummy-data";
import type { NavItem } from "@/lib/types";
import { canViewFeature } from "@/lib/utils/roles.utils";

/** First path segment: "/insight?chat=1" → "insight", "/" → "". */
export function routeSegment(pathname: string | null | undefined): string {
  return (pathname ?? "").replace(/^\/+/, "").split(/[/?#]/)[0] ?? "";
}

/** The nav entry that owns this URL, if any (matched on first segment). */
export function navItemForPath(pathname: string | null | undefined): NavItem | undefined {
  const segment = routeSegment(pathname);
  return segment ? NAV.find((n) => n.id === segment) : undefined;
}

/**
 * The page segment the chrome (Sidebar/Topbar) should treat as "current" —
 * or "" when the user may not view this page.
 *
 * Collapsing a forbidden page to "" is what keeps page-specific chrome from
 * leaking around the RouteGuard's "no access" panel: e.g. the Sidebar's chat
 * history and the Topbar's "New chat" button key off page === "insight", and
 * would otherwise still render for a user who typed /insight without the role.
 */
export function accessiblePage(
  pathname: string | null | undefined,
  roles: string[] | undefined,
): string {
  const item = navItemForPath(pathname);
  if (item && !canViewFeature(roles, item.feature)) return "";
  return routeSegment(pathname);
}

/** Nav entries this user may open, in sidebar order. */
export function allowedNavItems(roles: string[] | undefined): NavItem[] {
  return NAV.filter((n) => canViewFeature(roles, n.feature));
}

/**
 * Where "/" should send this user: the first page in sidebar order they can
 * open (so /insight stays the default for anyone who has it), or null if
 * they hold no feature role at all.
 */
export function landingPath(roles: string[] | undefined): string | null {
  const first = allowedNavItems(roles)[0];
  return first ? `/${first.id}` : null;
}
