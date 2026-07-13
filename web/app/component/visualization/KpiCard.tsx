'use client';
/**
 * KpiCard — a single headline metric with an optional trend chip and sparkline.
 *
 * Compact by design: the value uses `clamp(..., cqw, ...)` so it scales with the
 * card's own width (container query) and stays legible from ~320px chat bubbles
 * up to full dashboard width. The sparkline is a fluid inline SVG (no fixed px).
 */
import { useId, useMemo } from 'react';
import type { KpiCardData, VizComponentProps } from '@/lib/types/interface/features/visualization.interface';
import { formatValue, formatSignedPercent } from './format';
import { useThemeColors } from '@/hooks/useThemeColors';
import { VizError } from './VizStates';

export default function KpiCard({ data, options }: VizComponentProps<KpiCardData>) {
  const theme = useThemeColors();
  // Unique per component instance — two KPI cards with the same title (e.g. two
  // "Revenue" cards on one dashboard) would otherwise share a gradient id and
  // one would render with the other's fill. useId() is stable and SSR-safe.
  const gradientId = `kpi-spark-${useId()}`;

  // ── Validate: a KPI card is meaningless without a numeric value ──────────
  if (!data || typeof data.value !== 'number' || Number.isNaN(data.value)) {
    return <VizError message="KPI value is missing or not a number" />;
  }

  const { value, label, unit, delta, sparkline } = data;

  // Value formatting: per-card `format` wins, else global option, else auto.
  const valueText = formatValue(value, data.format ?? options?.valueFormat, unit);

  // Delta colour logic: which direction counts as "good"?
  const goodWhen = delta?.goodWhen ?? 'up';
  const dir = delta?.direction ?? (delta && delta.value < 0 ? 'down' : 'up');
  const tone =
    dir === 'flat' ? 'flat' : dir === goodWhen ? 'up' /* good */ : 'down' /* bad */;
  const arrow = dir === 'up' ? '▲' : dir === 'down' ? '▼' : '▬';

  // Sparkline geometry (fluid viewBox; width driven by CSS to 100%).
  const sparkPath = useMemo(() => {
    if (!Array.isArray(sparkline) || sparkline.length < 2) return null;
    const W = 100;
    const H = 32;
    const min = Math.min(...sparkline);
    const max = Math.max(...sparkline);
    const span = max - min || 1;
    const stepX = W / (sparkline.length - 1);
    const pts = sparkline.map((v, i) => {
      const x = i * stepX;
      const y = H - 2 - ((v - min) / span) * (H - 4);
      return [x, y] as const;
    });
    const line = pts.map((p) => p.join(',')).join(' ');
    const area = `0,${H} ${line} ${W},${H}`;
    return { line, area };
  }, [sparkline]);

  const accent = (Array.isArray(options?.colors) && options?.colors[0]) || theme.accent;

  return (
    <div className="viz-kpi">
      {/* Secondary label (title is already shown in the card header). */}
      {label ? <span className="viz-kpi-label">{label}</span> : null}

      <span className="viz-kpi-value" title={String(value)}>
        {valueText}
      </span>

      {delta ? (
        <div className="viz-kpi-row">
          <span
            className={`viz-kpi-delta viz-kpi-delta--${tone}`}
            aria-label={`change ${formatSignedPercent(dir === 'down' ? -Math.abs(delta.value) : Math.abs(delta.value))}`}
          >
            <span aria-hidden="true">{arrow}</span>
            {Math.abs(delta.value)}%
          </span>
          {delta.label ? <span className="viz-kpi-delta-note">{delta.label}</span> : null}
        </div>
      ) : null}

      {sparkPath ? (
        <svg
          className="viz-kpi-spark"
          viewBox="0 0 100 32"
          preserveAspectRatio="none"
          aria-hidden="true"
        >
          <defs>
            <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={accent} stopOpacity="0.22" />
              <stop offset="100%" stopColor={accent} stopOpacity="0" />
            </linearGradient>
          </defs>
          <polygon points={sparkPath.area} fill={`url(#${gradientId})`} />
          <polyline
            points={sparkPath.line}
            fill="none"
            stroke={accent}
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
            vectorEffect="non-scaling-stroke"
          />
        </svg>
      ) : null}
    </div>
  );
}
