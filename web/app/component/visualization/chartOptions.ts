/**
 * chartOptions.ts — shared Chart.js option builders so every canvas chart picks
 * up the same theme (fonts, axis/grid colours, tooltip styling) and the same
 * responsive behaviour (rotate ticks, move legend below, shrink fonts) on
 * narrow chat-bubble widths.
 */
import type { ChartOptions } from 'chart.js';
import type { FormatSpec } from '@/lib/types/interface/features/visualization.interface';
import type { ThemeColors } from './theme';
import { formatValue } from './format';

interface BuildArgs {
  theme: ThemeColors;
  isNarrow: boolean;
  showLegend: boolean;
  valueFormat?: FormatSpec;
  /** 'x' = vertical bars/lines, 'y' = horizontal bars. */
  indexAxis?: 'x' | 'y';
  stacked?: boolean;
}

/** Tooltip + legend + font styling common to all chart types. */
export function commonPlugins({
  theme,
  isNarrow,
  showLegend,
  valueFormat,
}: BuildArgs): ChartOptions['plugins'] {
  return {
    legend: {
      display: showLegend,
      // Narrow bubbles: legend goes *below* the chart, not beside it.
      position: isNarrow ? 'bottom' : 'top',
      align: 'start',
      labels: {
        color: theme.textMuted,
        boxWidth: 10,
        boxHeight: 10,
        borderRadius: 3,
        useBorderRadius: true,
        padding: isNarrow ? 8 : 14,
        font: { size: isNarrow ? 10 : 11, family: "'Plus Jakarta Sans', sans-serif" },
      },
    },
    tooltip: {
      backgroundColor: theme.text,
      titleColor: theme.surface,
      bodyColor: theme.surface,
      padding: 10,
      cornerRadius: 8,
      boxPadding: 4,
      titleFont: { weight: 600, family: "'Plus Jakarta Sans', sans-serif" },
      bodyFont: { family: "'Plus Jakarta Sans', sans-serif" },
      callbacks: {
        // Format the numeric value consistently in the tooltip.
        label: (ctx) => {
          const label = ctx.dataset.label ? `${ctx.dataset.label}: ` : '';
          const raw = ctx.parsed.y ?? ctx.parsed.x ?? ctx.parsed;
          return `${label}${formatValue(raw as number, valueFormat)}`;
        },
      },
    },
  };
}

/** Cartesian scales (category + linear) with theme-coloured ticks/grid. */
export function cartesianScales({
  theme,
  isNarrow,
  valueFormat,
  indexAxis = 'x',
  stacked = false,
}: BuildArgs): ChartOptions<'bar' | 'line'>['scales'] {
  const tickFont = { size: isNarrow ? 10 : 11, family: "'Plus Jakarta Sans', sans-serif" };
  const catAxis = {
    stacked,
    grid: { display: false, drawBorder: false },
    ticks: {
      color: theme.textMuted,
      font: tickFont,
      // Narrow: rotate long category labels instead of overlapping them.
      maxRotation: isNarrow ? 60 : 30,
      minRotation: isNarrow ? 45 : 0,
      autoSkip: true,
      autoSkipPadding: 6,
      callback(this: unknown, value: unknown, index: number) {
        // `this.getLabelForValue` gives the string label; truncate if long.
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        const label = String((this as any).getLabelForValue?.(value as number) ?? value);
        const max = isNarrow ? 8 : 14;
        return label.length > max ? `${label.slice(0, max - 1)}…` : label;
      },
    },
  };
  const valAxis = {
    stacked,
    beginAtZero: true,
    border: { display: false },
    grid: { color: theme.borderSoft, drawBorder: false },
    ticks: {
      color: theme.textMuted,
      font: tickFont,
      maxTicksLimit: isNarrow ? 5 : 7,
      callback: (v: unknown) => formatValue(v as number, valueFormat ?? 'compact'),
    },
  };

  // For horizontal bars the value axis is x and category axis is y.
  return indexAxis === 'y'
    ? // eslint-disable-next-line @typescript-eslint/no-explicit-any
      ({ x: valAxis, y: catAxis } as any)
    : // eslint-disable-next-line @typescript-eslint/no-explicit-any
      ({ x: catAxis, y: valAxis } as any);
}

/**
 * Full options object for bar/line charts. Returns `any` deliberately: the
 * same object is fed to both <Line> and <Bar> (whose ChartOptions generics
 * differ), and narrowing to a union isn't assignable to either individually.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export function buildCartesianOptions(args: BuildArgs): any {
  return {
    responsive: true,
    maintainAspectRatio: false, // fill ChartFrame's height
    indexAxis: args.indexAxis ?? 'x',
    interaction: { mode: 'index', intersect: false },
    layout: { padding: args.isNarrow ? 2 : 6 },
    plugins: commonPlugins(args),
    scales: cartesianScales(args),
  };
}
