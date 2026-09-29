// web/lib/utils/roles.utils.ts
//
// PURPOSE:
//   Shared Keycloak client-role parsing for frontend UI gating (hide/lock
//   elements the user can't act on). Mirrors the backend's
//   api/app/core/guards.py::_parse_role()/_allowed_names() exactly, so the
//   two never drift on shape.
//
// This is a UI-polish layer only — the backend enforces every one of these
// checks independently (see guards.py, datasources/router.py,
// annotations/router.py). Never trust this module as the security boundary;
// it exists so the UI doesn't invite the user into an action the backend
// will reject anyway.

const ADMIN_ROLE = "insightx-admin";

interface ParsedRole {
  prefix: string;
  name: string;
  permission: string;
}

/** Splits "prefix:name:permission" into its 3 parts, or null if malformed. */
export function parseRole(role: string): ParsedRole | null {
  const parts = role.split(":");
  if (parts.length !== 3) return null;
  return { prefix: parts[0], name: parts[1], permission: parts[2] };
}

/** True if `roles` grants `role` outright (exact match), or the admin bypass applies. */
export function hasRole(roles: string[] | undefined, role: string): boolean {
  const list = roles ?? [];
  return list.includes(ADMIN_ROLE) || list.includes(role);
}

/**
 * Derive the set of resource names granted via "{prefix}:{name}:{permission}"
 * roles — e.g. getAllowedNames(roles, "table", "read") for table:{name}:read.
 * Returns "all" for the admin bypass (insightx-admin) — NOT an unrestricted
 * empty Set, since an empty Set would incorrectly mean "nothing allowed."
 */
export function getAllowedNames(
  roles: string[] | undefined,
  prefix: string,
  permission: string = "read",
): Set<string> | "all" {
  const list = roles ?? [];
  if (list.includes(ADMIN_ROLE)) return "all";

  const names = new Set<string>();
  for (const role of list) {
    const parsed = parseRole(role);
    if (parsed && parsed.prefix === prefix && parsed.permission === permission) {
      names.add(parsed.name);
    }
  }
  return names;
}

/** True if `allowed` (from getAllowedNames) permits `name`. */
export function isNameAllowed(allowed: Set<string> | "all", name: string): boolean {
  return allowed === "all" || allowed.has(name);
}

/**
 * Feature pages this user may open, from `feat:{feature}:view` client roles
 * (e.g. feat:insight:view → "insight"). "all" for the insightx-admin bypass.
 *
 * The ONE place page-level access is decided: the Sidebar's nav filter, the
 * RouteGuard that blocks a page typed straight into the address bar, and the
 * landing page's "where do I send this user" choice all call this, so the
 * nav can never offer a page the guard then refuses (or vice versa).
 *
 * Note the `:view` permission — distinct from `feat:{datasource}:read`, which
 * grants a DATASOURCE, not a page.
 */
export function getAllowedFeatures(roles: string[] | undefined): Set<string> | "all" {
  return getAllowedNames(roles, "feat", "view");
}

/**
 * True if the user may open the page gated by `feature`. A route with no
 * feature (undefined) is open to every signed-in user.
 */
export function canViewFeature(roles: string[] | undefined, feature: string | undefined): boolean {
  if (!feature) return true;
  return isNameAllowed(getAllowedFeatures(roles), feature);
}

/**
 * Table names WITHIN `datasourceName` this user may see, derived from
 * `{datasourceName}:table:{tableName}:read` client roles — mirrors
 * api/app/core/guards.py::get_allowed_tables() exactly.
 *
 * NOT the same shape as getAllowedNames(roles, "table", "read") above: that
 * helper's parseRole() requires exactly 3 colon-separated segments
 * ("prefix:name:permission"), but a datasource-scoped table role has FOUR
 * ("{datasourceName}:table:{tableName}:read") — the datasource name is
 * scoped FIRST, before "table". parseRole() rejects every one of those roles
 * outright (wrong segment count), which silently produced an empty allowed
 * set for every non-admin user regardless of what was actually granted —
 * every table read as locked no matter how many table:read roles they held.
 * Prefix/suffix stripping (not split(':')) is required here for the same
 * reason the backend uses it: a datasource name is free-form and could
 * itself contain a colon.
 */
export function getAllowedTableNames(
  roles: string[] | undefined,
  datasourceName: string | null | undefined,
): Set<string> | "all" {
  const list = roles ?? [];
  if (list.includes(ADMIN_ROLE)) return "all";
  if (!datasourceName) return new Set();

  const prefix = `${datasourceName}:table:`;
  const suffix = ":read";
  const names = new Set<string>();
  for (const role of list) {
    if (role.startsWith(prefix) && role.endsWith(suffix)) {
      const tableName = role.slice(prefix.length, role.length - suffix.length);
      if (tableName) names.add(tableName);
    }
  }
  return names;
}
