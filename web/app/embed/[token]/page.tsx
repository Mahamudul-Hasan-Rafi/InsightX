"use client";

/**
 * app/embed/[token]/page.tsx
 *
 * M6 — Export Insight (Feature 107130, Story 115260): the chrome-less report
 * widget an <iframe> points at.
 *
 * ╔═══════════════════════════════════════════════════════════════════════╗
 * ║  UNAUTHENTICATED, and renders ONLY the report — no sidebar, no        ║
 * ║  topbar, no header, at any container size.                            ║
 * ╚═══════════════════════════════════════════════════════════════════════╝
 *
 * NO POLLING. An earlier draft polled a "current data" endpoint to keep a
 * chart live. A report is a static PDF, not a re-runnable query — "refresh"
 * means "the owner saved a new version". That is picked up automatically the
 * next time the host page loads this iframe, because the backend's
 * `get_public_view` presigns the CURRENT head PDF at request time. No
 * client-side timer, no repeated MinIO round trips for multi-megabyte
 * documents.
 *
 * Framing is permitted by the `frame-ancestors *` CSP header scoped to
 * /embed/:path* in next.config.ts.
 */

import { use } from "react";
import useSWR from "swr";

import { getPublicInsight } from "@/config/url.config";
import { publicGet, PublicApiError } from "@/lib/utils/public-fetch.utils";
import type { PublicInsightView } from "@/lib/types/interface/features/insightShare.interface";

import ShareStateScreen from "@/app/component/share/ShareStateScreen";
import PoweredByBadge from "@/app/component/share/PoweredByBadge";

export default function EmbeddedInsightPage({
  params,
}: {
  params: Promise<{ token: string }>;
}) {
  const { token } = use(params);

  const { data, error, isLoading } = useSWR<PublicInsightView>(
    getPublicInsight(token),
    publicGet,
    { shouldRetryOnError: false, revalidateOnFocus: false },
  );

  if (isLoading) {
    return <ShareStateScreen kind="loading" compact />;
  }

  if (error) {
    const apiError = error instanceof PublicApiError ? error : null;
    return (
      <ShareStateScreen
        kind={apiError?.kind ?? "error"}
        detail={apiError?.message}
        compact
      />
    );
  }

  if (!data) {
    return <ShareStateScreen kind="error" compact />;
  }

  return (
    <div
      className="ix"
      style={{
        display: "flex",
        flexDirection: "column",
        // Fills whatever the host iframe gives it, at any size — the "renders
        // at any container size" half of the AC. dvh rather than vh so a host
        // page opening the embed directly on a phone doesn't overflow by the
        // height of the browser toolbar.
        minHeight: "100dvh",
        padding: 8,
        boxSizing: "border-box",
        gap: 6,
      }}
    >
      <div style={{ flex: 1, minHeight: 0 }}>
        <iframe
          src={data.pdf_download_url}
          title={data.title}
          style={{
            width: "100%",
            height: "100%",
            border: "1px solid var(--border-soft)",
            borderRadius: 8,
          }}
        />
      </div>
      {data.watermark && <PoweredByBadge compact />}
    </div>
  );
}
