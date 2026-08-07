'use client';
/**
 * WaterfallChart — implemented as a stacked bar chart using the floating-bar
 * technique (spec §4.8), so NO extra package is needed:
 *
 *   • an invisible "base" dataset offsets each bar to its running-total start
 *   • a visible "delta" dataset draws the actual increase/decrease/total segment
 *
 * `total` bars rise from zero (absolute pillars); `increase`/`decrease` bars
 * float from the running total. Colours come from --success / --danger / accent
 * (overridable via options.colors).
 */
import { useMemo } from 'react';
import { Bar } from 'react-chartjs-2';
import type { ChartData, ChartOptions } from 'chart.js';
import type { WaterfallChartData, VizComponentProps } from '@/lib/types/interface/features/visualization.interface';
import { ensureChartsRegistered } from './chart-setup';
import { useThemeColors } from '@/hooks/useThemeColors';
import { formatValue } from './format';
import ChartFrame from './ChartFrame';
import { VizEmpty, VizError } from './VizStates';

export default function WaterfallChart({
  title,
  data,
  options,
}: VizComponentProps<WaterfallChartData>) {
  ensureChartsRegistered();
  const theme = useThemeColors();

  const valid = data && Array.isArray(data.items) && data.items.length > 0;

  // Resolve the three semantic colours (array or object override supported).
  const colors = useMemo(() => {
    const o = options?.colors;
    if (Array.isArray(o) && o.length >= 3) {
      return { increase: o[0], decrease: o[1], total: o[2] };
    }
    if (o && !Array.isArray(o)) {
      return {
        increase: o.increase ?? theme.success,
        decrease: o.decrease ?? theme.danger,
        total: o.total ?? theme.accent,
      };
    }
    return { increase: theme.success, decrease: theme.danger, total: theme.accent };
  }, [options?.colors, theme]);

  // ── Compute floating bars: walk items, tracking the running total ─────────
  const computed = useMemo(() => {
    if (!valid) return null;
    let running = 0;
    const labels: string[] = [];
    const base: number[] = []; // invisible offset
    const bar: number[] = []; // visible magnitude
    const fills: string[] = [];
    const actuals: number[] = []; // value shown in tooltip

    for (const item of data.items) {
      labels.push(item.label);
      if (item.type === 'total') {
        // Absolute pillar from zero. If value omitted, use the running total.
        const val = typeof item.value === 'number' ? item.value : running;
        running = val;
        base.push(0);
        bar.push(val);
        fills.push(colors.total);
        actuals.push(val);
      } else {
        const delta = item.value ?? 0;
        const start = running;
        running += delta;
        // Floating bar spans [min(start,end), max(start,end)].
        base.push(Math.min(start, running));
        bar.push(Math.abs(delta));
        fills.push(delta >= 0 ? colors.increase : colors.decrease);
        actuals.push(delta);
      }
    }
    return { labels, base, bar, fills, actuals };
  }, [valid, data, colors]);

  const chartData: ChartData<'bar'> = useMemo(() => {
    if (!computed) return { labels: [], datasets: [] };
    return {
      labels: computed.labels,
      datasets: [
        {
          // Invisible offset dataset — floats the visible bars to their start.
          label: 'base',
          data: computed.base,
          backgroundColor: 'transparent',
          stack: 'wf',
        },
        {
          label: 'value',
          data: computed.bar,
          backgroundColor: computed.fills,
          borderRadius: 4,
          borderSkipped: false,
          stack: 'wf',
          maxBarThickness: 48,
        },
      ],
    };
  }, [computed]);

  if (!valid) return <VizError message="Waterfall chart is missing its items array" />;
  if (!computed || computed.labels.length === 0) return <VizEmpty />;

  return (
    <ChartFrame title={title} height={options?.height ?? 270}>
      {({ isNarrow }) => {
        const opts: ChartOptions<'bar'> = {
          responsive: true,
          maintainAspectRatio: false,
          layout: { padding: isNarrow ? 2 : 6 },
          plugins: {
            legend: { display: false }, // synthetic datasets → no legend
            tooltip: {
              backgroundColor: theme.text,
              titleColor: theme.surface,
              bodyColor: theme.surface,
              padding: 10,
              cornerRadius: 8,
              filter: (item) => item.datasetIndex === 1, // hide the invisible base
              callbacks: {
                label: (ctx) =>
                  ` ${formatValue(computed.actuals[ctx.dataIndex], options?.valueFormat)}`,
              },
            },
          },
          scales: {
            x: {
              stacked: true,
              grid: { display: false },
              border: { display: false },
              ticks: {
                color: theme.textMuted,
                font: { size: isNarrow ? 10 : 11, family: "'Plus Jakarta Sans', sans-serif" },
                maxRotation: isNarrow ? 60 : 30,
                minRotation: isNarrow ? 45 : 0,
                autoSkip: false,
              },
            },
            y: {
              stacked: true,
              beginAtZero: true,
              grid: { color: theme.borderSoft },
              border: { display: false },
              ticks: {
                color: theme.textMuted,
                font: { size: isNarrow ? 10 : 11, family: "'Plus Jakarta Sans', sans-serif" },
                maxTicksLimit: isNarrow ? 5 : 7,
                callback: (v: unknown) => formatValue(v as number, options?.valueFormat ?? 'compact'),
              },
            },
          },
        };
        return <Bar data={chartData} options={opts} />;
      }}
    </ChartFrame>
  );
}
