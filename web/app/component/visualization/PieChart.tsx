'use client';
/**
 * PieChart — pie or donut (spec §4.7). One <Doughnut> is used for both: a 0%
 * cutout is a pie, a ~62% cutout is a donut (options.donut). Percentages are
 * shown in the tooltip; the legend moves below the chart on narrow widths.
 */
import { useMemo } from 'react';
import { Doughnut } from 'react-chartjs-2';
import type { ChartData, ChartOptions } from 'chart.js';
import type { PieChartData, VizComponentProps } from '@/lib/types/interface/features/visualization.interface';
import { ensureChartsRegistered } from './chart-setup';
import { useThemeColors, usePalette } from '@/hooks/useThemeColors';
import { formatValue } from './format';
import ChartFrame from './ChartFrame';
import { VizEmpty, VizError } from './VizStates';

export default function PieChart({ title, data, options }: VizComponentProps<PieChartData>) {
  ensureChartsRegistered();
  const theme = useThemeColors();
  const palette = usePalette(theme, options?.colors);

  const valid = data && Array.isArray(data.segments);
  const segments = valid ? data.segments.filter((s) => typeof s.value === 'number') : [];
  const total = segments.reduce((sum, s) => sum + s.value, 0);

  const chartData: ChartData<'doughnut'> = useMemo(
    () => ({
      labels: segments.map((s) => s.label),
      datasets: [
        {
          data: segments.map((s) => s.value),
          backgroundColor: segments.map((_, i) => palette[i % palette.length]),
          borderColor: theme.surface, // thin gap between slices in the surface colour
          borderWidth: 2,
          hoverOffset: 6,
        },
      ],
    }),
    [segments, palette, theme.surface],
  );

  if (!valid) return <VizError message="Pie chart is missing its segments array" />;
  if (segments.length === 0 || total <= 0) return <VizEmpty />;

  const showPct = options?.showPercentage !== false;

  return (
    <ChartFrame title={title} height={options?.height ?? 260}>
      {({ isNarrow }) => {
        const opts: ChartOptions<'doughnut'> = {
          responsive: true,
          maintainAspectRatio: false,
          cutout: options?.donut ? '62%' : '0%',
          layout: { padding: isNarrow ? 2 : 6 },
          plugins: {
            legend: {
              display: options?.legend !== false,
              position: isNarrow ? 'bottom' : 'right',
              labels: {
                color: theme.textMuted,
                boxWidth: 10,
                boxHeight: 10,
                borderRadius: 3,
                useBorderRadius: true,
                padding: isNarrow ? 8 : 12,
                font: { size: isNarrow ? 10 : 11, family: "'Plus Jakarta Sans', sans-serif" },
              },
            },
            tooltip: {
              backgroundColor: theme.text,
              titleColor: theme.surface,
              bodyColor: theme.surface,
              padding: 10,
              cornerRadius: 8,
              callbacks: {
                label: (ctx) => {
                  const v = ctx.parsed;
                  const pct = total > 0 ? ((v / total) * 100).toFixed(1) : '0';
                  const valStr = formatValue(v, options?.valueFormat);
                  return showPct ? ` ${ctx.label}: ${valStr} (${pct}%)` : ` ${ctx.label}: ${valStr}`;
                },
              },
            },
          },
        };
        return <Doughnut data={chartData} options={opts} />;
      }}
    </ChartFrame>
  );
}
