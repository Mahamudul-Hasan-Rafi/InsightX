'use client';
/**
 * VisualizationRenderer — the single entry point the chat UI renders.
 *
 * It owns the *chrome and safety net* shared by every visualization:
 *   • a consistent card shell (title / subtitle / surface)   → VizCard
 *   • the loading gate (payload still streaming)             → VizSkeleton
 *   • unknown-type handling                                  → VizError
 *   • a render-time error boundary                           → VizErrorBoundary
 *
 * The actual drawing is delegated to one self-contained sub-component per
 * `vizType`. Each sub-component validates its own `data` and handles its own
 * empty/malformed states (those are type-specific), then draws responsively.
 *
 * Field names for every payload are defined in VISUALIZATION_SPEC.md and typed
 * in ./types.ts — this dispatcher only narrows on `vizType`.
 */
import type { ComponentType } from 'react';
import './visualization.css';

import type { Visualization, VizComponentProps, VizType } from '@/lib/types/interface/features/visualization.interface';
import VizCard from './VizCard';
import { VizErrorBoundary, VizSkeleton, VizError } from './VizStates';

// One file per visualization type (all in this folder).
import KpiCard from './KpiCard';
import DataTable from './DataTable';
import PivotTable from './PivotTable';
import LineChart from './LineChart';
import BarChart from './BarChart';
import StackedBarChart from './StackedBarChart';
import PieChart from './PieChart';
import WaterfallChart from './WaterfallChart';
import ScatterPlot from './ScatterPlot';
import SankeyDiagram from './SankeyDiagram';
import GaugeChart from './GaugeChart';
import MapViz from './MapViz';

/** Registry: vizType → its component + a couple of chrome hints. */
interface RegistryEntry {
  // `any` here is deliberate: each component narrows its own data type; the
  // dispatcher can't know which at the union level.
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Component: ComponentType<VizComponentProps<any>>;
  /** Tables/maps manage their own edge-to-edge padding. */
  flush?: boolean;
}

const REGISTRY: Record<VizType, RegistryEntry> = {
  kpi_card: { Component: KpiCard },
  data_table: { Component: DataTable, flush: true },
  pivot_table: { Component: PivotTable, flush: true },
  line_chart: { Component: LineChart },
  bar_chart: { Component: BarChart },
  stacked_bar_chart: { Component: StackedBarChart },
  pie_chart: { Component: PieChart },
  waterfall_chart: { Component: WaterfallChart },
  scatter_plot: { Component: ScatterPlot },
  sankey_diagram: { Component: SankeyDiagram },
  gauge_chart: { Component: GaugeChart },
  map: { Component: MapViz },
};

export default function VisualizationRenderer(props: Visualization) {
  const { vizType, title, subtitle, data, options, loading } = props;

  // 1) Loading gate — payload not ready yet.
  if (loading || options?.loading) {
    return (
      <VizCard title={title} subtitle={subtitle}>
        <VizSkeleton />
      </VizCard>
    );
  }

  // 2) Unknown / unsupported vizType.
  const entry = REGISTRY[vizType as VizType];
  if (!entry) {
    return (
      <VizCard title={title || 'Visualization'} subtitle={subtitle}>
        <VizError
          message="Unsupported visualization type"
          detail={`vizType "${String(vizType)}" is not one of the 12 supported types`}
        />
      </VizCard>
    );
  }

  // 3) Missing data — render empty-ish error rather than crash.
  if (data == null) {
    return (
      <VizCard title={title} subtitle={subtitle}>
        <VizError message="No data provided for this visualization" />
      </VizCard>
    );
  }

  const { Component, flush } = entry;

  // 4) Draw the body inside the shared shell, guarded by the error boundary.
  return (
    <VizCard title={title} subtitle={subtitle} padBody={!flush}>
      {/* resetKey=data: if a later render supplies a new payload, the boundary
          clears any error thrown by a previous bad payload instead of latching. */}
      <VizErrorBoundary label={vizType} resetKey={data}>
        <Component title={title} subtitle={subtitle} data={data} options={options} />
      </VizErrorBoundary>
    </VizCard>
  );
}
