/**
 * format.ts — one place for turning raw numbers into display strings.
 *
 * The backend sends raw values; each component decides how to render them using
 * a `FormatSpec` (a preset string like "compact"/"currency" or a detailed
 * object). All formatting funnels through `formatValue` so KPI cards, axes,
 * tooltips and tables stay visually consistent.
 */
import type { FormatSpec, FormatObject } from '@/lib/types/interface/features/visualization.interface';

/** Normalise the preset|object union into a single object shape. */
function normalize(spec?: FormatSpec): FormatObject & { preset?: string } {
  if (!spec) return { style: 'number' };
  if (typeof spec === 'string') {
    switch (spec) {
      case 'compact':
        return { style: 'number', compact: true };
      case 'currency':
        return { style: 'currency', currency: 'BDT' };
      case 'percent':
        return { style: 'percent' };
      case 'date':
        return { preset: 'date' };
      case 'text':
        return { preset: 'text' };
      case 'number':
      default:
        return { style: 'number' };
    }
  }
  return spec;
}

/**
 * Format a single value. Never throws — bad input degrades to String(value).
 *
 * @param value  the raw value (number, or anything for "text"/"date")
 * @param spec   how to format it
 * @param unit   optional prefix/suffix hint (e.g. "BDT", "%")
 */
export function formatValue(value: unknown, spec?: FormatSpec, unit?: string): string {
  const cfg = normalize(spec);

  // Non-numeric presets short-circuit.
  if (cfg.preset === 'text') return value == null ? '—' : String(value);
  if (cfg.preset === 'date') {
    // Build the Date from the raw value's own type. Passing a numeric epoch
    // through String() first (e.g. String(1750000000000)) makes Date parse it
    // as a bogus date-string → NaN; a number must go straight to new Date(n).
    // Strings (ISO dates, "2024", etc.) keep their normal Date-string parsing.
    const d =
      value instanceof Date
        ? value
        : typeof value === 'number'
          ? new Date(value)
          : new Date(String(value));
    return isNaN(d.getTime())
      ? String(value ?? '—')
      : d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
  }

  const num = typeof value === 'number' ? value : Number(value);
  if (value == null || Number.isNaN(num)) return '—';

  try {
    const opts: Intl.NumberFormatOptions = {};
    if (cfg.style === 'currency') {
      opts.style = 'currency';
      opts.currency = cfg.currency || 'BDT';
      opts.maximumFractionDigits = cfg.precision ?? 0;
      opts.minimumFractionDigits = cfg.precision ?? 0;
    } else if (cfg.style === 'percent') {
      opts.style = 'percent';
      opts.maximumFractionDigits = cfg.precision ?? 1;
    } else {
      opts.maximumFractionDigits = cfg.precision ?? (cfg.compact ? 1 : 2);
    }
    if (cfg.compact) opts.notation = 'compact';

    let out = new Intl.NumberFormat(undefined, opts).format(num);
    // A bare unit that isn't a currency is appended as a suffix (e.g. "72%").
    if (unit && cfg.style !== 'currency') {
      out = unit === '%' ? `${out}${unit}` : `${out} ${unit}`;
    }
    return out;
  } catch {
    return String(value);
  }
}

/** Compact helper used for axis ticks where space is tight. */
export function formatCompact(value: number): string {
  return formatValue(value, 'compact');
}

/** Signed percentage for KPI deltas, e.g. +12.5% / -3.0%. */
export function formatSignedPercent(value: number, precision = 1): string {
  const sign = value > 0 ? '+' : '';
  return `${sign}${value.toFixed(precision)}%`;
}
