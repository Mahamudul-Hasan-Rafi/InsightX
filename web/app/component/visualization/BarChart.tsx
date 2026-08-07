'use client';
/**
 * BarChart — grouped bar chart (spec §4.5). Supports vertical (default) or
 * horizontal orientation via options.orientation; on very narrow widths it
 * auto-prefers horizontal bars, which stay readable when there are many
 * categories in a chat bubble.
 */
import { useMemo } from 'react';
import { Bar } from 'react-chartjs-2';
import type { ChartData } from 'chart.js';
import type { BarChartData, VizComponentProps } from '@/lib/types/interface/features/visualization.interface';
import { ensureChartsRegistered } from './chart-setup';
import { useThemeColors, usePalette } from '@/hooks/useThemeColors';
import { buildCartesianOptions } from './chartOptions';
import ChartFrame from './ChartFrame';
import { VizEmpty, VizError } from './VizStates';

export default function BarChart({ title, data, options }: VizComponentProps<BarChartData>) {
  ensureChartsRegistered();
  const theme = useThemeColors();
  const palette = usePalette(theme, options?.colors);

  const valid = data && Array.isArray(data.labels) && Array.isArray(data.series);
  const hasData = valid && data.series.some((s) => Array.isArray(s.data) && s.data.length > 0);

  const chartData: ChartData<'bar'> = useMemo(() => {
    if (!valid) return { labels: [], datasets: [] };
    const single = data.series.length === 1;
    return {
      labels: data.labels,
      datasets: data.series.map((s, i) => ({
        label: s.name,
        data: s.data,
        // A single series colours each bar from the palette for visual interest;
        // multiple series get one colour each (grouped).
        backgroundColor: single
          ? data.labels.map((_, j) => palette[j % palette.length])
          : palette[i % palette.length],
        borderRadius: 6,
        borderSkipped: false,
        maxBarThickness: 46,
      })),
    };
  }, [valid, data, palette]);

  if (!valid) return <VizError message="Bar chart data is missing labels or series" />;
  if (!hasData) return <VizEmpty />;

  const showLegend = options?.legend !== false && data.series.length > 1;

  return (
    <ChartFrame title={title} height={options?.height ?? 260}>
      {({ isNarrow }) => {
        // Auto horizontal when explicitly asked, or when narrow with many bars.
        const horizontal =
          options?.orientation === 'horizontal' ||
          (isNarrow && data.labels.length > 5 && options?.orientation !== 'vertical');
        return (
          <Bar
            data={chartData}
            options={buildCartesianOptions({
              theme,
              isNarrow,
              showLegend,
              valueFormat: options?.valueFormat,
              indexAxis: horizontal ? 'y' : 'x',
            })}
          />
        );
      }}
    </ChartFrame>
  );
}
