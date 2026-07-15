/**
 * chart-setup.ts — one-time Chart.js registration (tree-shaken build).
 *
 * Chart.js v4 ships modular; nothing renders unless the controllers/elements
 * we use are registered. `react-chartjs-2` does NOT auto-register, so every
 * chart component calls `ensureChartsRegistered()` (idempotent) before drawing.
 * The Sankey controller comes from the `chartjs-chart-sankey` plugin.
 */
import {
  Chart,
  CategoryScale,
  LinearScale,
  PointElement,
  LineElement,
  BarElement,
  ArcElement,
  Tooltip,
  Legend,
  Filler,
  LineController,
  BarController,
  PieController,
  DoughnutController,
  ScatterController,
  BubbleController,
} from 'chart.js';
import { SankeyController, Flow } from 'chartjs-chart-sankey';

let registered = false;

export function ensureChartsRegistered(): void {
  if (registered) return;
  Chart.register(
    // scales
    CategoryScale,
    LinearScale,
    // elements
    PointElement,
    LineElement,
    BarElement,
    ArcElement,
    // controllers (each typed react-chartjs-2 component needs its controller)
    LineController,
    BarController,
    PieController,
    DoughnutController,
    ScatterController,
    BubbleController,
    // plugins
    Tooltip,
    Legend,
    Filler,
    // sankey plugin
    SankeyController,
    Flow,
  );

  // Global defaults so every chart inherits the platform typeface/colours.
  Chart.defaults.font.family = "'Plus Jakarta Sans', system-ui, sans-serif";
  Chart.defaults.font.size = 12;
  // Mutate the duration in place — do NOT replace the whole `animation` object.
  // Chart.js copies only the keys present in `Object.keys(defaults.animation)`
  // (which includes `type`, `fn`, `from`, `to`) into each animated property's
  // resolved config. Reassigning to `{ duration: 350 }` drops `type`, so the
  // interpolator lookup returns undefined and Animation.tick throws
  // "this._fn is not a function". Setting the property preserves those keys.
  // (Chart.js's own type allows `animation: false`, which has no `duration` —
  // guard rather than assert, since a bare cast would silently break if that
  // were ever actually true.)
  if (Chart.defaults.animation) {
    Chart.defaults.animation.duration = 350;
  }

  registered = true;
}
