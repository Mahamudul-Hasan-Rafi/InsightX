'use client';
/**
 * LineChart — line / area chart (spec §4.4) via react-chartjs-2.
 *
 * Each series maps to a Chart.js line dataset coloured from the platform palette
 * (or options.colors). `area: true` (per-series or via options.area) fills under
 * the line with a translucent theme tint. Fully responsive through ChartFrame.
 */
import { useMemo } from 'react';
import { Line } from 'react-chartjs-2';
import type { ChartData } from 'chart.js';
import type { LineChartData, VizComponentProps } from '@/lib/types/interface/features/visualization.interface';
import { ensureChartsRegistered } from './chart-setup';
import { useThemeColors, usePalette } from '@/hooks/useThemeColors';
import { buildCartesianOptions } from './chartOptions';
import ChartFrame from './ChartFrame';
import { VizEmpty, VizError } from './VizStates';

export default function LineChart({ title, data, options }: VizComponentProps<LineChartData>) {
  ensureChartsRegistered();
  const theme = useThemeColors();
  const palette = usePalette(theme, options?.colors);

  // ── Validate ─────────────────────────────────────────────────────────────
  const valid = data && Array.isArray(data.labels) && Array.isArray(data.series);
  const hasData = valid && data.series.some((s) => Array.isArray(s.data) && s.data.length > 0);

  const chartData: ChartData<'line'> = useMemo(() => {
    if (!valid) return { labels: [], datasets: [] };
    return {
      labels: data.labels,
      datasets: data.series.map((s, i) => {
        const color = palette[i % palette.length];
        const filled = Boolean(s.area || options?.area);
        return {
          label: s.name,
          data: s.data,
          borderColor: color,
          backgroundColor: filled ? theme.alpha(color, 0.16) : color,
          fill: filled ? 'origin' : false,
          tension: 0.35, // gentle smoothing
          borderWidth: 2,
          pointRadius: 2,
          pointHoverRadius: 5,
          pointBackgroundColor: color,
        };
      }),
    };
  }, [valid, data, palette, options?.area, theme]);

  if (!valid) return <VizError message="Line chart data is missing labels or series" />;
  if (!hasData) return <VizEmpty />;

  const showLegend = options?.legend !== false && data.series.length > 1;

  return (
    <ChartFrame title={title} height={options?.height ?? 260}>
      {({ isNarrow }) => (
        <Line
          data={chartData}
          options={buildCartesianOptions({
            theme,
            isNarrow,
            showLegend,
            valueFormat: options?.valueFormat,
            stacked: options?.stacked,
          })}
        />
      )}
    </ChartFrame>
  );
}
