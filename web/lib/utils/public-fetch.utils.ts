// lib/utils/public-fetch.utils.ts
//
// Fetch helper for the UNAUTHENTICATED share/embed pages (M6 — Feature 107130,
// Stories 115259 + 115260).
//
// WHY THIS EXISTS RATHER THAN REUSING fetch.utils.ts
// ──────────────────────────────────────────────────
// The normal `get`/`post` helpers wrap `authFetch`, which:
//   • forces credentials: 'include' on every request, and
//   • on a 401, silently attempts a token refresh and then HARD-REDIRECTS the
//     browser to Keycloak's login page.
//
// Both are exactly right for the app. Both are exactly wrong here: a public
// share link must render for someone with no InsightX account, and bouncing
// them to a login screen is the specific failure Story 115259 exists to avoid.
//
// So this module talks to the backend with a plain `fetch` and no credential
// handling at all — a 4xx is surfaced as a typed error for the page to render
// inline, never as a navigation.
//
// COOKIES ARE STILL SENT. `credentials: 'same-origin'` (the browser default,
// stated explicitly here so the intent is unmistakable) means a viewer who
// DOES happen to have an active InsightX session has their auth cookie
// travel with the request — which is what makes PRIVATE shares work, since
// the backend needs the viewer's email to match against `allowed_emails`. The
// difference from authFetch is that the absence of a session is a normal,
// handled outcome rather than a redirect trigger.

/** Distinguishes the four states a share token can be in, so pages can render the right message. */
export type PublicFetchErrorKind = "not_found" | "gone" | "forbidden" | "error";

export class PublicApiError extends Error {
  readonly status: number;
  readonly kind: PublicFetchErrorKind;

  constructor(status: number, message: string) {
    super(message);
    this.name = "PublicApiError";
    this.status = status;
    this.kind = kindFromStatus(status);
  }
}

function kindFromStatus(status: number): PublicFetchErrorKind {
  // Mirrors app/modules/public_share/router.py's mapping exactly:
  //   404 token doesn't exist · 410 revoked or expired · 403 not a recipient
  if (status === 404) return "not_found";
  if (status === 410) return "gone";
  if (status === 403) return "forbidden";
  return "error";
}

/** Pulls FastAPI's `detail` out of an error body, falling back to a generic message. */
async function messageFromResponse(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (body && typeof body.detail === "string") return body.detail;
  } catch {
    // Non-JSON error body (e.g. a proxy's HTML 502 page) — fall through.
  }
  return `Request failed (HTTP ${res.status})`;
}

/**
 * GETs a public endpoint. Throws `PublicApiError` on any non-2xx so callers can
 * branch on `.kind` instead of parsing message strings.
 */
export async function publicGet<TResponse>(url: string): Promise<TResponse> {
  const res = await fetch(url, {
    method: "GET",
    credentials: "same-origin",
    headers: { Accept: "application/json" },
    // Share/embed content is live data — never serve it from the HTTP cache,
    // or a revoked link could keep rendering from a stale 200.
    cache: "no-store",
  });

  if (!res.ok) {
    throw new PublicApiError(res.status, await messageFromResponse(res));
  }
  return (await res.json()) as TResponse;
}
