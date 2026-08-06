'use client';
/**
 * SankeyDiagram — flow diagram (spec §4.10) via the `chartjs-chart-sankey`
 * plugin (registered in chart-setup). Our {nodes, links} payload is mapped to
 * the plugin's {from, to, flow} rows plus a node→label map. Node colours come
 * from options.colors (id→colour map) or the palette by node order.
 */
import { useMemo } from 'react';
import { Chart } from 'react-chartjs-2';
import type { SankeyDiagramData, VizComponentProps } from '@/lib/types/interface/features/visualization.interface';
import { ensureChartsRegistered } from './chart-setup';
import { useThemeColors } from '@/hooks/useThemeColors';
import { formatValue } from './format';
import ChartFrame from './ChartFrame';
import { VizEmpty, VizError } from './VizStates';

export default function SankeyDiagram({
  title,
  data,
  options,
}: VizComponentProps<SankeyDiagramData>) {
  ensureChartsRegistered();
  const theme = useThemeColors();

  const valid = data && Array.isArray(data.links);
  const hasData = valid && data.links.length > 0;

  // Determine node order + labels (explicit nodes, else inferred from links).
  const { labelMap, colorMap } = useMemo(() => {
    const ids: string[] = [];
    const push = (id: string) => {
      if (id && !ids.includes(id)) ids.push(id);
    };
    (data?.nodes ?? []).forEach((n) => push(n.id));
    (data?.links ?? []).forEach((l) => {
      push(l.source);
      push(l.target);
    });

    const labels: Record<string, string> = {};
    (data?.nodes ?? []).forEach((n) => {
      labels[n.id] = n.label ?? n.id;
    });
    ids.forEach((id) => {
      if (!(id in labels)) labels[id] = id;
    });

    const override =
      options?.colors && !Array.isArray(options.colors)
        ? (options.colors as Record<string, string>)
        : undefined;
    const colors: Record<string, string> = {};
    ids.forEach((id, i) => {
      colors[id] = override?.[id] ?? theme.palette[i % theme.palette.length];
    });
    return { labelMap: labels, colorMap: colors };
  }, [data, options?.colors, theme.palette]);

  // Chart.js sankey dataset. Typed loosely — the plugin augments chart.js at
  // runtime; a narrow cast keeps this readable without fighting the types.
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const chartData: any = useMemo(() => {
    if (!valid) return { datasets: [] };
    return {
      datasets: [
        {
          label: title,
          data: data.links.map((l) => ({ from: l.source, to: l.target, flow: l.value })),
          labels: labelMap,
          // eslint-disable-next-line @typescript-eslint/no-explicit-any
          colorFrom: (c: any) => colorMap[c.dataset.data[c.dataIndex]?.from] ?? theme.palette[0],
          // eslint-disable-next-line @typescript-eslint/no-explicit-any
          colorTo: (c: any) => colorMap[c.dataset.data[c.dataIndex]?.to] ?? theme.palette[1],
          colorMode: 'gradient',
          alpha: 0.55,
          borderWidth: 0,
          size: 'max',
        },
      ],
    };
  }, [valid, data, labelMap, colorMap, title, theme.palette]);

  if (!valid) return <VizError message="Sankey diagram is missing its links array" />;
  if (!hasData) return <VizEmpty />;

  return (
    <ChartFrame title={title} height={options?.height ?? 300} narrowHeight={240}>
      {() => {
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        const opts: any = {
          responsive: true,
          maintainAspectRatio: false,
          layout: { padding: 6 },
          plugins: {
            legend: { display: false },
            tooltip: {
              backgroundColor: theme.text,
              titleColor: theme.surface,
              bodyColor: theme.surface,
              padding: 10,
              cornerRadius: 8,
              callbacks: {
                // eslint-disable-next-line @typescript-eslint/no-explicit-any
                label: (ctx: any) => {
                  const d = ctx.dataset.data[ctx.dataIndex];
                  const from = labelMap[d.from] ?? d.from;
                  const to = labelMap[d.to] ?? d.to;
                  return `${from} → ${to}: ${formatValue(d.flow, options?.valueFormat)}`;
                },
              },
            },
          },
        };
        return <Chart type={'sankey' as never} data={chartData} options={opts} aria-label={title} />;
      }}
    </ChartFrame>
  );
}
