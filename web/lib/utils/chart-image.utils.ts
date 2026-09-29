// web/lib/utils/chart-image.utils.ts
//
// Renders a Visualization envelope (see VISUALIZATION_SPEC.md) to a PNG Blob
// using vega-lite/vega-embed — the same charting grammar the rest of the app
// could render live — so "Shared files" chart images come from the exact
// data the UI already has, instead of a second, backend-side implementation
// (this replaced an earlier matplotlib renderer in api/) that could drift
// from what the frontend actually shows.
//
// Only the vizTypes app/modules/nl_query/visualization_builder.py actually
// emits as charts get a spec mapping (bar/stacked-bar/line/pie/scatter).
// kpi_card, data_table, and anything else return `null` — same as any other
// best-effort archival step, this quietly skips rather than guessing a
// layout for a shape it wasn't designed for.

// NO top-level runtime import of vega / vega-lite / vega-embed — see the lazy
// import in renderSpecToPngBlob() for why. `import type` is fine: it is
// erased at compile time and never evaluates the package.
import type { TopLevelSpec } from "vega-lite";
import type {
  Visualization,
  CartesianData,
  PieChartData,
  ScatterPlotData,
} from "@/lib/types/interface/features/visualization.interface";
import { resolveThemeColors } from "@/app/component/visualization/theme";

/**
 * Series colours + page background for the exported PNG, READ FROM THE LIVE
 * THEME rather than hard-coded here.
 *
 * `resolveThemeColors()` (the same helper the on-screen Chart.js components
 * use) resolves --c1..--c7 and --surface off the real cascade and normalises
 * them to plain `rgb()` strings, which vega-lite's colour parser accepts
 * unconditionally. So an archived chart image matches what the user saw on
 * screen, and re-theming via globals.css carries into exported artifacts too
 * instead of leaving them on last season's palette.
 *
 * Resolved per call, not once at module load: the values are read from a
 * probe element, so a module-level constant would capture whatever the
 * cascade looked like at import time.
 */
function chartTheme(): { palette: string[]; background: string } {
  const t = resolveThemeColors();
  return {
    palette: [t.c1, t.c2, t.c3, t.c4, t.c5, t.c6, t.c7],
    background: t.surface,
  };
}

function cartesianToSpec(
  viz: Visualization<CartesianData>,
  mark: "bar" | "line",
  stacked: boolean,
): TopLevelSpec | null {
  const labels = viz.data?.labels;
  const series = viz.data?.series;
  if (!labels?.length || !series?.length) return null;

  const values = labels.flatMap((label, i) =>
    series.map((s) => ({ label, series: s.name, value: s.data[i] ?? null })),
  );
  const multi = series.length > 1;
  const theme = chartTheme();

  return {
    $schema: "https://vega.github.io/schema/vega-lite/v6.json",
    width: 640,
    height: 360,
    background: theme.background,
    title: viz.title,
    data: { values },
    mark: { type: mark, point: mark === "line" },
    encoding: {
      x: { field: "label", type: "nominal", sort: null, axis: { labelAngle: -45 } },
      y: { field: "value", type: "quantitative" },
      ...(multi
        ? { color: { field: "series", type: "nominal", scale: { range: theme.palette } } }
        : {}),
      // Grouped (not stacked) bars need an explicit offset per series —
      // vega-lite stacks bars by default the moment `color` is encoded.
      ...(mark === "bar" && multi && !stacked
        ? { xOffset: { field: "series" } }
        : {}),
    },
  } as TopLevelSpec;
}

function pieToSpec(viz: Visualization<PieChartData>): TopLevelSpec | null {
  const segments = viz.data?.segments;
  if (!segments?.length) return null;
  const theme = chartTheme();

  return {
    $schema: "https://vega.github.io/schema/vega-lite/v6.json",
    width: 360,
    height: 360,
    background: theme.background,
    title: viz.title,
    data: { values: segments },
    mark: { type: "arc" },
    encoding: {
      theta: { field: "value", type: "quantitative" },
      color: { field: "label", type: "nominal", scale: { range: theme.palette } },
    },
  } as TopLevelSpec;
}

function scatterToSpec(viz: Visualization<ScatterPlotData>): TopLevelSpec | null {
  const series = viz.data?.series;
  if (!series?.length) return null;
  const multi = series.length > 1;

  const values = series.flatMap((s) =>
    s.points.map((p) => ({ x: p.x, y: p.y, series: s.name })),
  );
  const theme = chartTheme();

  return {
    $schema: "https://vega.github.io/schema/vega-lite/v6.json",
    width: 640,
    height: 360,
    background: theme.background,
    title: viz.title,
    data: { values },
    mark: "point",
    encoding: {
      x: { field: "x", type: "quantitative", title: viz.data?.xLabel },
      y: { field: "y", type: "quantitative", title: viz.data?.yLabel },
      ...(multi
        ? { color: { field: "series", type: "nominal", scale: { range: theme.palette } } }
        : {}),
    },
  } as TopLevelSpec;
}

/**
 * Maps a Visualization envelope to a vega-lite spec, or null if its vizType
 * has no chart-image mapping here (kpi_card, data_table, pivot_table,
 * waterfall_chart, sankey_diagram, gauge_chart, map).
 */
export function visualizationToSpec(viz: Visualization): TopLevelSpec | null {
  switch (viz.vizType) {
    case "bar_chart":
      return cartesianToSpec(viz as Visualization<CartesianData>, "bar", false);
    case "stacked_bar_chart":
      return cartesianToSpec(viz as Visualization<CartesianData>, "bar", true);
    case "line_chart":
      return cartesianToSpec(viz as Visualization<CartesianData>, "line", false);
    case "pie_chart":
      return pieToSpec(viz as Visualization<PieChartData>);
    case "scatter_plot":
      return scatterToSpec(viz as Visualization<ScatterPlotData>);
    default:
      return null;
  }
}

/**
 * Renders a vega-lite spec to a PNG Blob in a detached, off-screen container
 * (never inserted visibly). Returns null on any render failure — this is a
 * best-effort archival step, never something that should interrupt chat.
 */
async function renderSpecToPngBlob(spec: TopLevelSpec): Promise<Blob | null> {
  const container = document.createElement("div");
  container.style.cssText = "position:fixed; top:-9999px; left:-9999px;";
  document.body.appendChild(container);
  try {
    // Loaded LAZILY, only when a chart image is actually rendered — this is
    // load-bearing, not a bundle-size nicety.
    //
    // vega-lite (pulled in by vega-embed) globally patches
    // `Set.prototype.toJSON` the moment it is evaluated, so JSON.stringify
    // turns every Set into the string "Set(...)". This module is imported by
    // app/insight/page.tsx, and a top-level import meant the Next.js SERVER
    // evaluated vega while server-rendering that page. The patch then leaked
    // into the whole server process (RSC and SSR share one set of globals),
    // and React's RSC serializer — which encodes Next's own page payload,
    // including a Set of missing parallel-route slots (`m`) — logged
    // "Only plain objects can be passed to Client Components from Server
    // Components. Set objects are not supported" on every later page, and
    // shipped that Set to the client as the string "Set()".
    //
    // This function only ever runs in the browser (it needs `document`), so
    // importing here keeps vega out of the server entirely.
    const { default: embed } = await import("vega-embed");
    const result = await embed(container, spec, { renderer: "canvas", actions: false });
    const dataUrl = await result.view.toImageURL("png", 2);
    const blob = await (await fetch(dataUrl)).blob();
    result.finalize();
    return blob;
  } catch (err) {
    console.warn("[InsightX] Chart PNG render failed (non-fatal):", err);
    return null;
  } finally {
    container.remove();
  }
}

/** Renders a Visualization envelope straight to a PNG Blob, or null if unsupported/failed. */
export async function renderVisualizationToPng(viz: Visualization): Promise<Blob | null> {
  const spec = visualizationToSpec(viz);
  if (!spec) return null;
  return renderSpecToPngBlob(spec);
}
