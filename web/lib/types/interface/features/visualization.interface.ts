/**
 * types.ts — the normative TypeScript contract for every visualization payload.
 *
 * These interfaces mirror `VISUALIZATION_SPEC.md` field-for-field. The backend
 * emits JSON matching the `Visualization` envelope; the frontend dispatcher
 * (`VisualizationRenderer`) narrows on `vizType` and hands `data`/`options` to
 * the matching sub-component. Keep this file and the spec in lock-step.
 */

// ── Enum of every supported visualization ────────────────────────────────────
export type VizType =
  | 'kpi_card'
  | 'data_table'
  | 'pivot_table'
  | 'line_chart'
  | 'bar_chart'
  | 'stacked_bar_chart'
  | 'pie_chart'
  | 'waterfall_chart'
  | 'scatter_plot'
  | 'sankey_diagram'
  | 'gauge_chart'
  | 'map';

// ── Shared numeric formatting spec (see spec §2.1) ───────────────────────────
export type FormatPreset =
  | 'number'
  | 'compact'
  | 'currency'
  | 'percent'
  | 'date'
  | 'text';

export interface FormatObject {
  style?: 'number' | 'currency' | 'percent';
  currency?: string; // e.g. "BDT", "USD"
  precision?: number; // fraction digits
  compact?: boolean; // 1.2M style
}

/** A preset string OR a detailed object. */
export type FormatSpec = FormatPreset | FormatObject;

// ── Shared options bag (all keys optional) ───────────────────────────────────
export interface VizOptions {
  /** Palette override — wins over the platform's --c1..--c5 default. */
  colors?: string[] | Record<string, string>;
  height?: number;
  valueFormat?: FormatSpec;
  legend?: boolean;
  stacked?: boolean;
  orientation?: 'vertical' | 'horizontal';
  pageSize?: number;
  showPercentage?: boolean;
  donut?: boolean;
  area?: boolean;
  bubble?: boolean;
  /** Explicit loading flag — forces the loading state regardless of data. */
  loading?: boolean;
  // Allow forward-compatible extra keys without weakening the known ones.
  [key: string]: unknown;
}

// ── The envelope = props of <VisualizationRenderer /> ────────────────────────
export interface Visualization<TData = unknown> {
  vizType: VizType | string; // string tolerated so unknown types render an error, not a type break
  title: string;
  subtitle?: string;
  data: TData;
  options?: VizOptions;
  /** UI-only: force loading skeleton (e.g. while the payload streams in). */
  loading?: boolean;
}

// ── Per-type data payloads ───────────────────────────────────────────────────

export interface KpiDelta {
  value: number;
  direction?: 'up' | 'down' | 'flat';
  label?: string;
  goodWhen?: 'up' | 'down';
}
export interface KpiCardData {
  value: number;
  label?: string;
  unit?: string;
  format?: FormatSpec;
  delta?: KpiDelta;
  sparkline?: number[];
}

export interface TableColumn {
  key: string;
  label: string;
  align?: 'left' | 'right' | 'center';
  format?: FormatSpec;
}
export interface DataTableData {
  columns: TableColumn[];
  rows: Array<Record<string, unknown>>;
}

export interface PivotRow {
  label: string;
  values: Array<number | null>;
  total?: number;
}
export interface PivotTableData {
  rowLabel: string;
  columns: string[];
  rows: PivotRow[];
  columnTotals?: number[];
  grandTotal?: number;
}

export interface Series {
  name: string;
  data: number[];
  area?: boolean;
}
export interface CartesianData {
  labels: string[];
  series: Series[];
}
export type LineChartData = CartesianData;
export type BarChartData = CartesianData;
export type StackedBarChartData = CartesianData;

export interface PieSegment {
  label: string;
  value: number;
}
export interface PieChartData {
  segments: PieSegment[];
}

export type WaterfallType = 'increase' | 'decrease' | 'total';
export interface WaterfallItem {
  label: string;
  value?: number; // omitted on a trailing "total" → computed as running sum
  type: WaterfallType;
}
export interface WaterfallChartData {
  items: WaterfallItem[];
}

export interface ScatterPoint {
  x: number;
  y: number;
  r?: number; // bubble radius → promotes the series to a bubble chart
  label?: string;
}
export interface ScatterSeries {
  name: string;
  points: ScatterPoint[];
}
export interface ScatterPlotData {
  xLabel?: string;
  yLabel?: string;
  series: ScatterSeries[];
}

export interface SankeyNode {
  id: string;
  label?: string;
}
export interface SankeyLink {
  source: string;
  target: string;
  value: number;
}
export interface SankeyDiagramData {
  nodes?: SankeyNode[];
  links: SankeyLink[];
}

export interface GaugeThreshold {
  upTo: number;
  color: string; // semantic token name OR any CSS colour
}
export interface GaugeChartData {
  value: number;
  min?: number;
  max?: number;
  unit?: string;
  label?: string;
  thresholds?: GaugeThreshold[];
}

export interface ChoroplethRegion {
  id: string;
  name?: string;
  value: number;
}
export interface ChoroplethMapData {
  mode: 'choropleth';
  geoUrl: string | object;
  idKey?: string; // dotted path into a feature, default "properties.id"
  valueLabel?: string;
  regions: ChoroplethRegion[];
}
export interface MapPoint {
  lat: number;
  lng: number;
  label?: string;
  value?: number;
}
export interface PointMapData {
  mode: 'points';
  center?: [number, number];
  zoom?: number;
  points: MapPoint[];
}
export type MapData = ChoroplethMapData | PointMapData;

/** Props every sub-component receives from the dispatcher. */
export interface VizComponentProps<TData> {
  title: string;
  subtitle?: string;
  data: TData;
  options?: VizOptions;
}
