/**
 * exampleData.ts — one example payload per visualization type, matching the
 * schemas in VISUALIZATION_SPEC.md. Used by the demo page to visually verify
 * theme-matching, responsiveness and pagination. Banking/ERP/HR flavoured to
 * mirror the platform's real domains.
 */
import type { Visualization } from '@/lib/types/interface/features/visualization.interface';

// A 47-row dataset so pagination shows multiple pages (1–10 of 47).
const branchRows = Array.from({ length: 47 }, (_, i) => ({
  branch: `Branch ${String(i + 1).padStart(2, '0')}`,
  region: ['Dhaka', 'Chattogram', 'Khulna', 'Sylhet'][i % 4],
  deposits: 250_000_000 + i * 37_500_000,
  growth: (i % 9) / 100 - 0.02,
}));

export const EXAMPLES: Visualization[] = [
  {
    vizType: 'kpi_card',
    title: 'Total Deposits',
    subtitle: 'As of 30 Jun 2026',
    data: {
      value: 4_820_000_000,
      unit: 'BDT',
      format: 'compact',
      delta: { value: 12.5, direction: 'up', label: 'vs last quarter' },
      sparkline: [40, 42, 39, 45, 48, 51, 55],
    },
  },
  {
    vizType: 'data_table',
    title: 'Branch Deposits',
    subtitle: '47 branches',
    data: {
      columns: [
        { key: 'branch', label: 'Branch', align: 'left', format: 'text' },
        { key: 'region', label: 'Region', align: 'left', format: 'text' },
        { key: 'deposits', label: 'Deposits', align: 'right', format: 'currency' },
        { key: 'growth', label: 'Growth', align: 'right', format: 'percent' },
      ],
      rows: branchRows,
    },
    options: { sortable: true },
  },
  {
    vizType: 'pivot_table',
    title: 'Quarterly Revenue by Segment',
    subtitle: 'BDT crore',
    data: {
      rowLabel: 'Segment',
      columns: ['Q1', 'Q2', 'Q3', 'Q4', 'FY'],
      rows: [
        { label: 'Retail', values: [120, 132, 141, 150, 543] },
        { label: 'SME', values: [80, 85, 90, 95, 350] },
        { label: 'Corporate', values: [200, 210, 220, 230, 860] },
        { label: 'Treasury', values: [60, 58, 63, 66, 247] },
      ],
      columnTotals: [460, 485, 514, 541, 2000],
    },
    options: { valueFormat: 'number' },
  },
  {
    vizType: 'line_chart',
    title: 'Deposits vs Loans',
    subtitle: 'Trailing 6 months (BDT bn)',
    data: {
      labels: ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun'],
      series: [
        { name: 'Deposits', data: [40, 42, 45, 48, 51, 55], area: true },
        { name: 'Loans', data: [30, 33, 31, 36, 39, 41] },
      ],
    },
  },
  {
    vizType: 'bar_chart',
    title: 'Revenue by Business Line',
    subtitle: 'FY2026 (BDT crore)',
    data: {
      labels: ['Retail', 'SME', 'Corporate', 'Treasury', 'Cards'],
      series: [{ name: 'Revenue', data: [320, 210, 540, 180, 95] }],
    },
  },
  {
    vizType: 'stacked_bar_chart',
    title: 'Quarterly Revenue Mix',
    subtitle: 'By segment (BDT crore)',
    data: {
      labels: ['Q1', 'Q2', 'Q3', 'Q4'],
      series: [
        { name: 'Retail', data: [120, 130, 140, 150] },
        { name: 'SME', data: [80, 85, 90, 95] },
        { name: 'Corporate', data: [200, 210, 220, 230] },
      ],
    },
  },
  {
    vizType: 'pie_chart',
    title: 'Portfolio Composition',
    subtitle: 'Share of assets',
    data: {
      segments: [
        { label: 'Retail', value: 45 },
        { label: 'SME', value: 25 },
        { label: 'Corporate', value: 20 },
        { label: 'Treasury', value: 10 },
      ],
    },
    options: { donut: true },
  },
  {
    vizType: 'waterfall_chart',
    title: 'Loan Book Movement',
    subtitle: 'Opening → Closing (BDT crore)',
    data: {
      items: [
        { label: 'Opening', value: 1000, type: 'total' },
        { label: 'New Loans', value: 350, type: 'increase' },
        { label: 'Repaid', value: -180, type: 'decrease' },
        { label: 'Write-off', value: -40, type: 'decrease' },
        { label: 'Closing', type: 'total' },
      ],
    },
  },
  {
    vizType: 'scatter_plot',
    title: 'Risk vs Exposure',
    subtitle: 'Corporate accounts',
    data: {
      xLabel: 'Risk score',
      yLabel: 'Exposure (BDT cr)',
      series: [
        {
          name: 'Corporate',
          points: [
            { x: 12, y: 3.4, r: 8, label: 'Acme Ltd' },
            { x: 18, y: 5.1, r: 14, label: 'Globex' },
            { x: 24, y: 2.2, r: 6, label: 'Initech' },
            { x: 31, y: 6.8, r: 18, label: 'Umbrella' },
            { x: 40, y: 4.0, r: 10, label: 'Soylent' },
          ],
        },
      ],
    },
  },
  {
    vizType: 'sankey_diagram',
    title: 'Funds Flow',
    subtitle: 'Sources → Uses',
    data: {
      nodes: [
        { id: 'deposits', label: 'Deposits' },
        { id: 'borrowings', label: 'Borrowings' },
        { id: 'loans', label: 'Loans' },
        { id: 'investments', label: 'Investments' },
        { id: 'reserve', label: 'Reserve' },
      ],
      links: [
        { source: 'deposits', target: 'loans', value: 700 },
        { source: 'deposits', target: 'investments', value: 200 },
        { source: 'deposits', target: 'reserve', value: 100 },
        { source: 'borrowings', target: 'loans', value: 150 },
        { source: 'borrowings', target: 'investments', value: 50 },
      ],
    },
  },
  {
    vizType: 'gauge_chart',
    title: 'Capital Adequacy Ratio',
    subtitle: 'Regulatory minimum 10%',
    data: {
      value: 13.8,
      min: 0,
      max: 20,
      unit: '%',
      label: 'CAR',
      thresholds: [
        { upTo: 10, color: 'danger' },
        { upTo: 14, color: 'warn' },
        { upTo: 20, color: 'success' },
      ],
    },
  },
  {
    vizType: 'map',
    title: 'Deposits by Country',
    subtitle: 'Choropleth (world-atlas)',
    data: {
      mode: 'choropleth',
      // Public world topology; matched by numeric ISO id (needs network).
      geoUrl: 'https://cdn.jsdelivr.net/npm/world-atlas@2/countries-110m.json',
      idKey: 'id',
      valueLabel: 'Deposits',
      regions: [
        { id: '050', name: 'Bangladesh', value: 4200 },
        { id: '356', name: 'India', value: 3100 },
        { id: '586', name: 'Pakistan', value: 1400 },
        { id: '144', name: 'Sri Lanka', value: 900 },
        { id: '104', name: 'Myanmar', value: 500 },
      ],
    },
  },
];

/** A second map example (point mode) shown alongside the choropleth. */
export const POINT_MAP_EXAMPLE: Visualization = {
  vizType: 'map',
  title: 'Branch Network',
  subtitle: 'Point map (Leaflet · needs network tiles)',
  data: {
    mode: 'points',
    center: [23.7, 90.4],
    zoom: 6,
    points: [
      { lat: 23.81, lng: 90.41, label: 'Dhaka HQ', value: 1250 },
      { lat: 22.35, lng: 91.83, label: 'Chattogram', value: 890 },
      { lat: 22.84, lng: 89.54, label: 'Khulna', value: 430 },
      { lat: 24.9, lng: 91.87, label: 'Sylhet', value: 360 },
    ],
  },
};
