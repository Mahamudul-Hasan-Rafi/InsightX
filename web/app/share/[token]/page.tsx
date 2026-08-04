"use client";

/**
 * app/share/[token]/page.tsx
 *
 * M6 — Export Insight (Feature 107130, Story 115259): the read-only page a
 * share link opens.
 *
 * ╔═══════════════════════════════════════════════════════════════════════╗
 * ║  UNAUTHENTICATED. Renders for viewers with no InsightX account.       ║
 * ╚═══════════════════════════════════════════════════════════════════════╝
 *
 * The auth-and-chrome bypass works via `usePathname()` inside
 * AuthProvider + AppShell, driven by the `PUBLIC_PATH_PREFIXES` list in
 * lib/utils/public-paths.ts. Rules that apply to anything at a path in that
 * list:
 *   • no useAuth() — AuthProvider does NOT install its context here, so any
 *     accidental call throws (which is the correct fail-loud posture).
 *   • no get/post from fetch.utils.ts — those go through authFetch, which
 *     redirects to Keycloak on 401. Use publicGet from public-fetch.utils.ts.
 *   • no toast.* — the ToastContainer is technically mounted (it lives inside
 *     Providers, which sits above AppShell's public-path branch), but an
 *     anonymous viewer landing on a dead link needs a full-page explanation,
 *     not a transient toast. Render errors inline.
 *
 * A PRIVATE share still resolves for a signed-in recipient — publicGet sends
 * same-origin cookies, so the backend sees the viewer's email and matches it
 * against allowed_emails. The difference from the authenticated app is that
 * having no session is a normal outcome here, not a redirect trigger.
 */

import { use } from "react";
import useSWR from "swr";

import { getPublicInsight } from "@/config/url.config";
import { publicGet, PublicApiError } from "@/lib/utils/public-fetch.utils";
import type { PublicInsightView } from "@/lib/types/interface/features/insightShare.interface";

import ShareStateScreen from "@/app/component/share/ShareStateScreen";
import PoweredByBadge from "@/app/component/share/PoweredByBadge";

export default function SharedInsightPage({
  params,
}: {
  // Next 16 delivers route params as a Promise; use() unwraps it client-side.
  params: Promise<{ token: string }>;
}) {
  const { token } = use(params);

  const { data, error, isLoading } = useSWR<PublicInsightView>(
    getPublicInsight(token),
    publicGet,
    {
      // A revoked or expired link returns 410 forever — retrying just burns
      // requests and keeps the viewer staring at a spinner.
      shouldRetryOnError: false,
      revalidateOnFocus: false,
    },
  );

  if (isLoading) {
    return <ShareStateScreen kind="loading" />;
  }

  if (error) {
    const apiError = error instanceof PublicApiError ? error : null;
    return (
      <ShareStateScreen
        kind={apiError?.kind ?? "error"}
        detail={apiError?.message}
      />
    );
  }

  if (!data) {
    return <ShareStateScreen kind="error" />;
  }

  return (
    <div className="ix" style={{ display: "block", minHeight: "100vh" }}>
      <div
        style={{
          maxWidth: 1040,
          margin: "0 auto",
          padding: "32px 24px 48px",
        }}
      >
        {/* Minimal header — enough to give the report context, no app chrome. */}
        <header style={{ marginBottom: 20 }}>
          <div
            style={{
              fontSize: 11,
              letterSpacing: 0.6,
              textTransform: "uppercase",
              color: "var(--text-faint)",
              marginBottom: 6,
            }}
          >
            Shared report
          </div>
          <h1 style={{ margin: 0, fontSize: 24, lineHeight: 1.25 }}>{data.title}</h1>
          <div style={{ fontSize: 12, color: "var(--text-faint)", marginTop: 8 }}>
            Created {new Date(data.created_at).toLocaleDateString()}
          </div>
        </header>

        {/* Native browser PDF rendering — no PDF.js dependency. */}
        <div
          style={{
            border: "1px solid var(--border-soft)",
            borderRadius: 12,
            overflow: "hidden",
            height: "78vh",
            minHeight: 480,
          }}
        >
          <iframe
            src={data.pdf_download_url}
            title={data.title}
            style={{ width: "100%", height: "100%", border: "none" }}
          />
        </div>

        {data.watermark && <PoweredByBadge style={{ marginTop: 28 }} />}
      </div>
    </div>
  );
}
