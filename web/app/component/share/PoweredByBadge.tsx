/**
 * component/share/PoweredByBadge.tsx
 *
 * M6 — Export Insight (Feature 107130, Story 115260):
 * "Watermark option (small 'Powered by InsightX' badge, toggleable) per the M6
 *  branding requirement in spec."
 *
 * Rendered on /share/{token} and /embed/{token} only when the share record has
 * `watermark: true` (the default — the owner turns it off in the Share modal).
 *
 * Deliberately not a link: the badge appears on pages hosted inside third-party
 * wikis and intranets, where an unexpected outbound navigation from an embedded
 * widget is hostile. It brands, it doesn't recruit.
 */

interface PoweredByBadgeProps {
  style?: React.CSSProperties;
  /** Smaller type for the embed widget, which may be only a few hundred pixels tall. */
  compact?: boolean;
}

export default function PoweredByBadge({ style, compact = false }: PoweredByBadgeProps) {
  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        gap: 6,
        fontSize: compact ? 10 : 11.5,
        color: "var(--text-faint)",
        letterSpacing: 0.3,
        ...style,
      }}
    >
      <span
        aria-hidden
        style={{
          width: compact ? 5 : 6,
          height: compact ? 5 : 6,
          borderRadius: "50%",
          background: "var(--accent, #2563eb)",
          display: "inline-block",
        }}
      />
      Powered by InsightX
    </div>
  );
}
