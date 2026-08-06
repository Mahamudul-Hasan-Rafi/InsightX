'use client';
/**
 * ScatterPlot — scatter or bubble chart (spec §4.9). If any point carries an
 * `r` (radius) the series is drawn as a bubble chart; otherwise plain points.
 * x/y axis titles come from data.xLabel / data.yLabel.
 */
import { useMemo } from 'react';
import { Chart } from 'react-chartjs-2';
import type { ChartData, ChartOptions } from 'chart.js';
import type { ScatterPlotData, VizComponentProps } from '@/lib/types/interface/features/visualization.interface';
import { ensureChartsRegistered } from './chart-setup';
import { useThemeColors, usePalette } from '@/hooks/useThemeColors';
import { formatValue } from './format';
import ChartFrame from './ChartFrame';
import { VizEmpty, VizError } from './VizStates';

export default function ScatterPlot({ title, data, options }: VizComponentProps<ScatterPlotData>) {
  ensureChartsRegistered();
  const theme = useThemeColors();
  const palette = usePalette(theme, options?.colors);

  const valid = data && Array.isArray(data.series);
  const hasData =
    valid && data.series.some((s) => Array.isArray(s.points) && s.points.length > 0);

  // Bubble mode if any point declares a radius, or options.bubble is set.
  const isBubble =
    options?.bubble === true ||
    (valid && data.series.some((s) => s.points?.some((p) => typeof p.r === 'number')));

  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const chartData: ChartData<any> = useMemo(() => {
    if (!valid) return { datasets: [] };
    return {
      datasets: data.series.map((s, i) => {
        const color = palette[i % palette.length];
        return {
          label: s.name,
          data: s.points.map((p) => ({
            x: p.x,
            y: p.y,
            r: isBubble ? (p.r ?? 6) : undefined,
            _label: p.label,
          })),
          backgroundColor: theme.alpha(color, 0.6),
          borderColor: color,
          borderWidth: 1,
          pointRadius: isBubble ? undefined : 5,
          pointHoverRadius: isBubble ? undefined : 7,
        };
      }),
    };
  }, [valid, data, palette, theme, isBubble]);

  if (!valid) return <VizError message="Scatter plot is missing its series array" />;
  if (!hasData) return <VizEmpty />;

  const tickFont = { family: "'Plus Jakarta Sans', sans-serif" };

  return (
    <ChartFrame title={title} height={options?.height ?? 280}>
      {({ isNarrow }) => {
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        const opts: ChartOptions<any> = {
          responsive: true,
          maintainAspectRatio: false,
          layout: { padding: isNarrow ? 2 : 6 },
          plugins: {
            legend: {
              display: options?.legend !== false && data.series.length > 1,
              position: isNarrow ? 'bottom' : 'top',
              align: 'start',
              labels: {
                color: theme.textMuted,
                boxWidth: 10,
                boxHeight: 10,
                usePointStyle: true,
                font: { size: isNarrow ? 10 : 11, ...tickFont },
              },
            },
            tooltip: {
              backgroundColor: theme.text,
              titleColor: theme.surface,
              bodyColor: theme.surface,
              padding: 10,
              cornerRadius: 8,
              callbacks: {
                // eslint-disable-next-line @typescript-eslint/no-explicit-any
                label: (ctx: any) => {
                  // eslint-disable-next-line @typescript-eslint/no-explicit-any
                  const raw = ctx.raw as any;
                  const name = raw?._label ? `${raw._label} — ` : '';
                  return `${name}(${formatValue(raw.x, options?.valueFormat)}, ${formatValue(raw.y, options?.valueFormat)})`;
                },
              },
            },
          },
          scales: {
            x: {
              title: {
                display: !!data.xLabel && !isNarrow,
                text: data.xLabel,
                color: theme.textMuted,
                font: { size: 11, ...tickFont },
              },
              grid: { color: theme.borderSoft },
              border: { display: false },
              ticks: {
                color: theme.textMuted,
                font: { size: isNarrow ? 10 : 11, ...tickFont },
                maxTicksLimit: isNarrow ? 5 : 8,
                callback: (v: unknown) => formatValue(v as number, 'compact'),
              },
            },
            y: {
              title: {
                display: !!data.yLabel && !isNarrow,
                text: data.yLabel,
                color: theme.textMuted,
                font: { size: 11, ...tickFont },
              },
              grid: { color: theme.borderSoft },
              border: { display: false },
              ticks: {
                color: theme.textMuted,
                font: { size: isNarrow ? 10 : 11, ...tickFont },
                maxTicksLimit: isNarrow ? 5 : 7,
                callback: (v: unknown) => formatValue(v as number, 'compact'),
              },
            },
          },
        };
        return (
          <Chart
            type={isBubble ? 'bubble' : 'scatter'}
            data={chartData}
            options={opts}
            aria-label={title}
          />
        );
      }}
    </ChartFrame>
  );
}
