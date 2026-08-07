'use client';
/**
 * GaugeChart — a semi-circular gauge (spec §4.11).
 *
 * Implemented as a self-contained responsive SVG rather than a canvas doughnut +
 * absolutely-positioned needle: the SVG approach keeps the needle pivot exactly
 * on the arc centre at every width (no alignment drift in narrow chat bubbles)
 * while keeping the same data contract. Threshold zones colour the arc from
 * --danger / --warn / --success (overridable). The readout scales with width.
 */
import { useMemo } from 'react';
import type { GaugeChartData, VizComponentProps } from '@/lib/types/interface/features/visualization.interface';
import { useThemeColors } from '@/hooks/useThemeColors';
import { resolveSemantic } from './theme';
import { formatValue } from './format';
import { VizError } from './VizStates';

/** Point on a circle; angles measured in degrees, 180°=left, 0°=right, 90°=top. */
function polar(cx: number, cy: number, r: number, deg: number) {
  const a = (deg * Math.PI) / 180;
  return { x: cx + r * Math.cos(a), y: cy - r * Math.sin(a) };
}
/** SVG arc path across the top semicircle (start angle > end angle). */
function arcPath(cx: number, cy: number, r: number, startDeg: number, endDeg: number) {
  const s = polar(cx, cy, r, startDeg);
  const e = polar(cx, cy, r, endDeg);
  const largeArc = Math.abs(startDeg - endDeg) > 180 ? 1 : 0;
  // sweep-flag 1 = clockwise on screen (left → top → right).
  return `M ${s.x} ${s.y} A ${r} ${r} 0 ${largeArc} 1 ${e.x} ${e.y}`;
}

export default function GaugeChart({ title, data, options }: VizComponentProps<GaugeChartData>) {
  const theme = useThemeColors();

  if (!data || typeof data.value !== 'number' || Number.isNaN(data.value)) {
    return <VizError message="Gauge value is missing or not a number" />;
  }

  const min = data.min ?? 0;
  const max = data.max ?? 100;
  const span = max - min || 1;
  const clamped = Math.max(min, Math.min(max, data.value));
  const fraction = (clamped - min) / span; // 0..1

  // Geometry (viewBox is fixed; SVG scales fluidly to the container width).
  const W = 200;
  const H = 116;
  const CX = 100;
  const CY = 104;
  const R = 84;
  const STROKE = 16;

  // Map a value to its angle on the 180°→0° sweep.
  const angleFor = (v: number) => 180 - ((v - min) / span) * 180;

  // Colour override palette (array) or fall back to the semantic zone colours.
  const overrides = Array.isArray(options?.colors) ? options?.colors : undefined;

  // Build coloured zones from thresholds; else a single accent arc.
  const zones = useMemo(() => {
    const list = data.thresholds && data.thresholds.length > 0 ? data.thresholds : null;
    if (!list) return [{ from: min, to: max, color: theme.accent }];
    // `prev` walks along the arc as the start of each zone. It is kept clamped
    // to [min, max] so a threshold whose upTo overshoots max (AI/NL-generated
    // specs aren't guaranteed well-formed) can't push a later zone's `from` past
    // its clamped `to` and produce a negative-sweep arc drawn outside the gauge.
    let prev = min;
    return list
      .slice()
      .sort((a, b) => a.upTo - b.upTo)
      .map((t, i) => {
        const to = Math.min(Math.max(t.upTo, min), max);
        const zone = {
          from: prev,
          to: Math.max(prev, to), // never sweep backwards
          color: overrides?.[i] ?? resolveSemantic(t.color, theme),
        };
        prev = zone.to;
        return zone;
      })
      // Drop zero-width zones left behind once a threshold has been clamped to max.
      .filter((z) => z.to > z.from);
  }, [data.thresholds, min, max, theme, overrides]);

  // Needle endpoint.
  const needle = polar(CX, CY, R - STROKE / 2 - 2, angleFor(clamped));
  const label = data.label ?? title;

  return (
    <div className="viz-gauge-wrap" style={{ maxWidth: 360, margin: '0 auto' }}>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        width="100%"
        role="img"
        aria-label={`${label}: ${formatValue(clamped, undefined, data.unit)} of ${formatValue(max, undefined, data.unit)}`}
        style={{ display: 'block', overflow: 'visible' }}
      >
        {/* Track (full sweep, faint) */}
        <path
          d={arcPath(CX, CY, R, 180, 0)}
          fill="none"
          stroke={theme.borderSoft}
          strokeWidth={STROKE}
          strokeLinecap="round"
        />
        {/* Coloured zones */}
        {zones.map((z, i) => (
          <path
            key={i}
            d={arcPath(CX, CY, R, angleFor(z.from), angleFor(z.to))}
            fill="none"
            stroke={z.color}
            strokeWidth={STROKE}
            strokeLinecap="butt"
            opacity={0.9}
          />
        ))}
        {/* Needle + hub */}
        <line
          x1={CX}
          y1={CY}
          x2={needle.x}
          y2={needle.y}
          stroke={theme.text}
          strokeWidth={3}
          strokeLinecap="round"
        />
        <circle cx={CX} cy={CY} r={6} fill={theme.text} />
        <circle cx={CX} cy={CY} r={2.5} fill={theme.surface} />

        {/* Min / max end labels */}
        <text x={16} y={H - 2} fontSize={9} fill={theme.textFaint} textAnchor="middle">
          {formatValue(min, options?.valueFormat ?? 'compact')}
        </text>
        <text x={W - 16} y={H - 2} fontSize={9} fill={theme.textFaint} textAnchor="middle">
          {formatValue(max, options?.valueFormat ?? 'compact')}
        </text>
      </svg>

      {/* Big readout overlaid near the centre-bottom. */}
      <div className="viz-gauge-readout">
        <div className="viz-gauge-value">{formatValue(clamped, data.thresholds ? undefined : options?.valueFormat, data.unit)}</div>
        {label ? <div className="viz-gauge-label">{label}</div> : null}
      </div>
    </div>
  );
}
