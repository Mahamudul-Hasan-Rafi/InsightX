'use client';
/**
 * StackedBarChart — same data shape as BarChart but series are stacked
 * (spec §4.6). Each series is a palette colour; the axes are configured as
 * stacked. Honours options.orientation and narrow-width adaptations.
 */
import { useMemo } from 'react';
import { Bar } from 'react-chartjs-2';
import type { ChartData } from 'chart.js';
import type { StackedBarChartData, VizComponentProps } from '@/lib/types/interface/features/visualization.interface';
import { ensureChartsRegistered } from './chart-setup';
import { useThemeColors, usePalette } from '@/hooks/useThemeColors';
import { buildCartesianOptions } from './chartOptions';
import ChartFrame from './ChartFrame';
import { VizEmpty, VizError } from './VizStates';

export default function StackedBarChart({
  title,
  data,
  options,
}: VizComponentProps<StackedBarChartData>) {
  ensureChartsRegistered();
  const theme = useThemeColors();
  const palette = usePalette(theme, options?.colors);

  const valid = data && Array.isArray(data.labels) && Array.isArray(data.series);
  const hasData = valid && data.series.some((s) => Array.isArray(s.data) && s.data.length > 0);

  const chartData: ChartData<'bar'> = useMemo(() => {
    if (!valid) return { labels: [], datasets: [] };
    return {
      labels: data.labels,
      datasets: data.series.map((s, i) => ({
        label: s.name,
        data: s.data,
        backgroundColor: palette[i % palette.length],
        borderRadius: 3,
        borderSkipped: false,
        maxBarThickness: 52,
      })),
    };
  }, [valid, data, palette]);

  if (!valid) return <VizError message="Stacked bar data is missing labels or series" />;
  if (!hasData) return <VizEmpty />;

  const showLegend = options?.legend !== false;

  return (
    <ChartFrame title={title} height={options?.height ?? 270}>
      {({ isNarrow }) => {
        const horizontal = options?.orientation === 'horizontal';
        return (
          <Bar
            data={chartData}
            options={buildCartesianOptions({
              theme,
              isNarrow,
              showLegend,
              valueFormat: options?.valueFormat,
              indexAxis: horizontal ? 'y' : 'x',
              stacked: true, // ← the defining trait
            })}
          />
        );
      }}
    </ChartFrame>
  );
}
