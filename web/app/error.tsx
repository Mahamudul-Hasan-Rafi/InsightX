"use client"; // Error boundaries must be Client Components

/**
 * app/error.tsx — last-resort UI for an unhandled render/effect error.
 *
 * WHY THIS EXISTS: until now the app had NO error boundary anywhere, so a
 * single thrown exception in any page replaced the entire screen with Next's
 * default error page (or, in production, a bare "Application error"). That is
 * exactly what a broken deep link used to do — `datasources.find is not a
 * function` took down the whole data-source page rather than degrading.
 *
 * The underlying cause of that specific crash is fixed at the source (see
 * lib/hooks/useDatasources.ts). This boundary is the backstop for the NEXT
 * one, so an unexpected failure costs the user a recoverable panel instead of
 * the application.
 *
 * NOTE (Next.js 16): the recovery prop is `unstable_retry`, not the `reset`
 * you may remember from Next 13-15. Both exist, but they differ:
 * `unstable_retry()` re-FETCHES and re-renders the boundary's children, while
 * `reset()` only clears the error state and re-renders with whatever data is
 * already cached. Since our failures are overwhelmingly data-shaped, retry is
 * the one that can actually recover. See
 * node_modules/next/dist/docs/01-app/03-api-reference/03-file-conventions/error.md.
 *
 * Scope caveat: an error.tsx boundary does NOT catch errors thrown by the
 * layout at its own level — app/layout.tsx (Providers, AuthProvider,
 * AppShell) sits outside this boundary. Covering that would need
 * app/global-error.tsx, which replaces the whole document including <html>;
 * not added here because a failure that deep should be loud, not papered over.
 */

import { useEffect } from "react";

import Icon from "@/app/component/common/Icon";

export default function Error({
  error,
  unstable_retry,
}: {
  error: Error & { digest?: string };
  unstable_retry: () => void;
}) {
  useEffect(() => {
    // No error-reporting service is wired up in this app yet, so the console
    // is the only sink. `digest` is the server-side correlation id Next
    // generates when the error came from a server render — it is the only
    // handle on the real message, which is redacted in production builds.
    console.error("Unhandled application error:", error);
  }, [error]);

  return (
    <div className="page-inner fade-up">
      <div className="empty-state" style={{ marginTop: 80 }}>
        <div className="es-ic" style={{ color: "var(--danger)" }}>
          <Icon name="alert" size={22} />
        </div>
        <h3>Something went wrong</h3>
        <p>
          This page hit an unexpected error and couldn&apos;t finish loading.
          Retrying will re-fetch its data — if it keeps failing, check that the
          backend is running.
        </p>
        {error.digest && (
          <p
            className="mono"
            style={{ fontSize: 12, color: "var(--text-faint)", marginTop: 8 }}
          >
            Reference: {error.digest}
          </p>
        )}
        <button
          className="btn btn-primary"
          style={{ marginTop: 18 }}
          onClick={() => unstable_retry()}
        >
          <Icon name="refresh" size={14} /> Try again
        </button>
      </div>
    </div>
  );
}
