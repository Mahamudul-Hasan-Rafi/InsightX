"use client";

/**
 * component/share/ShareStateScreen.tsx
 *
 * M6 — Export Insight (Feature 107130). The loading and failure states for the
 * public /share/{token} and /embed/{token} pages.
 *
 * Split into its own component because those two pages must NOT use the app's
 * toast system: there is no ToastContainer under app/(public)/ (see that route
 * group's layout.tsx), and an anonymous viewer who lands on a dead link needs
 * a full-page explanation anyway, not a transient toast.
 *
 * The four `kind`s map 1:1 onto what the backend distinguishes
 * (api/app/modules/public_share/router.py):
 *
 *   not_found → 404  the token was never valid
 *   gone      → 410  it was valid, but has been revoked or has expired
 *   forbidden → 403  a private link, and this viewer isn't a recipient
 *   error     → anything else
 *
 * Wording is deliberately non-technical and reveals nothing about whether the
 * underlying insight exists — the viewer is outside the platform, and a
 * message like "insight 3f2a… not found" would leak both an id and its
 * existence.
 */

import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";

export type ShareStateKind =
  | "loading"
  | "not_found"
  | "gone"
  | "forbidden"
  | "error";

interface ShareStateScreenProps {
  kind: ShareStateKind;
  /** The backend's `detail` message, shown as secondary text when present. */
  detail?: string;
  /** Render inside the page flow instead of filling the viewport (used for partial failures). */
  inline?: boolean;
  /** Compact variant for the embed widget, which may be only a few hundred pixels tall. */
  compact?: boolean;
}

const COPY: Record<
  Exclude<ShareStateKind, "loading">,
  { icon: string; title: string; body: string }
> = {
  not_found: {
    icon: "x",
    title: "This link isn’t valid",
    body: "Double-check the address, or ask whoever shared it to send a new link.",
  },
  gone: {
    // A clock rather than a cross: revoked-or-expired is about a link's
    // lifetime running out, not about the address being wrong.
    icon: "clock",
    title: "This link is no longer available",
    body: "It was either revoked by its owner or has passed its expiry date.",
  },
  forbidden: {
    icon: "lock",
    title: "You don’t have access to this link",
    body: "It was shared with specific people. Sign in with the email address it was sent to, or ask the owner to add you.",
  },
  error: {
    icon: "bolt",
    title: "Something went wrong",
    body: "We couldn’t load this insight. Please try again in a moment.",
  },
};

export default function ShareStateScreen({
  kind,
  detail,
  inline = false,
  compact = false,
}: ShareStateScreenProps) {
  const wrapperStyle: React.CSSProperties = inline
    ? { padding: "32px 16px", textAlign: "center" }
    : {
        minHeight: compact ? "100%" : "100vh",
        display: "grid",
        placeItems: "center",
        padding: 24,
        textAlign: "center",
      };

  if (kind === "loading") {
    return (
      <div className="ix" style={wrapperStyle}>
        <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 10 }}>
          <Spinner size={compact ? 18 : 24} style={{ margin: 0 }} />
          <span style={{ opacity: 0.6, fontSize: 14 }}>Loading…</span>
        </div>
      </div>
    );
  }

  const { icon, title, body } = COPY[kind];

  return (
    <div className="ix" style={wrapperStyle}>
      <div style={{ maxWidth: 420 }}>
        <div style={{ marginBottom: 12, opacity: 0.5 }}>
          <Icon name={icon} size={compact ? 22 : 30} />
        </div>
        <p
          style={{
            fontWeight: 700,
            margin: "0 0 8px",
            fontSize: compact ? 14 : 17,
          }}
        >
          {title}
        </p>
        <p
          style={{
            margin: 0,
            fontSize: compact ? 12 : 13.5,
            color: "var(--text-muted)",
            lineHeight: 1.55,
          }}
        >
          {body}
        </p>
        {/* The backend's own message, when it adds something the generic copy
            above doesn't already say. */}
        {detail && detail !== body && (
          <p
            style={{
              margin: "12px 0 0",
              fontSize: 12,
              color: "var(--text-faint)",
            }}
          >
            {detail}
          </p>
        )}
      </div>
    </div>
  );
}
