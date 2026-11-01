# VISUALIZATION_SPEC.md

Contract between the InsightX backend (NL → SQL → viz payload) and the frontend
`<VisualizationRenderer />`. Every payload the backend emits, and every component
in `web/app/component/visualization/`, must conform to the schemas below —
**field names are normative**.

> This file was authored to describe the data shape each visualization component
> consumes. If the backend’s emitter and these schemas ever disagree, treat this
> file as the source of truth and reconcile the emitter to it.

---

## 1. Envelope

Every visualization is one JSON object with this outer shape. It maps 1:1 to the
props of `<VisualizationRenderer />`.

```jsonc
{
  "vizType": "kpi_card",     // one of the 12 enum values (see §3)
  "title":   "Total Deposits",
  "subtitle": "As of 30 Jun 2026",   // optional
  "data":    { /* shape depends on vizType — see §4 */ },
  "options": { /* optional, chart-specific — see §2 */ }
}
```

| Field      | Type   | Required | Notes                                                        |
| ---------- | ------ | -------- | ------------------------------------------------------------ |
| `vizType`  | string | ✅       | Enum, see §3. Unknown values render a friendly error.        |
| `title`    | string | ✅       | Used as heading **and** to build the chart `aria-label`.     |
| `subtitle` | string | –        | Small muted line under the title.                            |
| `data`     | object | ✅       | Per-type payload. A missing/!malformed `data` renders inline error, never crashes. |
| `options`  | object | –        | Per-type visual config. Never carries data.                  |

---

## 2. Shared `options`

All keys optional. Type-specific keys are listed per §4.

| Key            | Type                  | Default            | Applies to        | Meaning                                                              |
| -------------- | --------------------- | ------------------ | ----------------- | ------------------------------------------------------------------- |
| `colors`       | `string[]`            | theme `--c1…--c5`  | all charts        | Series/segment palette. **Overrides** the platform default palette. |
| `height`       | number (px)           | per-type           | charts            | Base height; still fully responsive to container width.             |
| `valueFormat`  | `FormatSpec` (§2.1)   | `"number"`         | charts/tables     | Default numeric formatting for values/axes.                         |
| `legend`       | boolean               | `true`             | charts w/ legend  | Show/hide legend. On narrow widths legend moves below the chart.    |
| `stacked`      | boolean               | `false`            | line/bar          | Stack series.                                                       |
| `orientation`  | `"vertical"\|"horizontal"` | `"vertical"`  | bar/stacked bar   | Bar direction. `horizontal` is auto-preferred on very narrow widths.|
| `pageSize`     | number                | `10`               | tables            | Rows per page.                                                     |

### 2.1 `FormatSpec`

A string preset **or** an object. Presets: `"number"`, `"compact"` (1.2M),
`"currency"`, `"percent"`, `"date"`, `"text"`.

```jsonc
"valueFormat": { "style": "currency", "currency": "BDT", "precision": 0, "compact": true }
```

---

## 3. `vizType` enum

`kpi_card` · `data_table` · `pivot_table` · `line_chart` · `bar_chart` ·
`stacked_bar_chart` · `pie_chart` · `waterfall_chart` · `scatter_plot` ·
`sankey_diagram` · `gauge_chart` · `map`

---

## 4. Per-type `data` schemas + example payloads

### 4.1 `kpi_card`

```jsonc
"data": {
  "value": 4820000000,            // required — the headline number
  "label": "Total Deposits",      // optional (falls back to title)
  "unit": "BDT",                  // optional prefix/suffix hint
  "format": "compact",            // optional FormatSpec, overrides options.valueFormat
  "delta": {                      // optional trend chip
    "value": 12.5,                // magnitude (already a %, unless direction set by sign)
    "direction": "up",            // "up" | "down" | "flat"  (up=good by default)
    "label": "vs last month",
    "goodWhen": "up"              // optional: which direction is coloured success
  },
  "sparkline": [40, 42, 39, 45, 48, 51, 55]   // optional mini trend
}
```
Example envelope:
```json
{ "vizType": "kpi_card", "title": "Total Deposits", "subtitle": "As of 30 Jun 2026",
  "data": { "value": 4820000000, "unit": "BDT", "format": "compact",
    "delta": { "value": 12.5, "direction": "up", "label": "vs last quarter" },
    "sparkline": [40,42,39,45,48,51,55] } }
```

### 4.2 `data_table`

```jsonc
"data": {
  "columns": [
    { "key": "branch",  "label": "Branch",   "align": "left",  "format": "text" },
    { "key": "deposits","label": "Deposits", "align": "right", "format": "currency" },
    { "key": "growth",  "label": "Growth",   "align": "right", "format": "percent" }
  ],
  "rows": [                               // array of objects keyed by column.key
    { "branch": "Dhaka Main", "deposits": 1250000000, "growth": 0.132 },
    { "branch": "Chattogram", "deposits":  890000000, "growth": 0.081 }
  ]
}
```
Pagination is client-side over `rows` (`options.pageSize`, default 10).

### 4.3 `pivot_table`

```jsonc
"data": {
  "rowLabel": "Branch",                   // header for the first (row-dimension) column
  "columns": ["Jan", "Feb", "Mar", "Q1"], // pivoted column headers
  "rows": [
    { "label": "Dhaka",      "values": [120, 132, 141, 393] },
    { "label": "Chattogram", "values": [ 88,  91,  95, 274] }
  ],
  "columnTotals": [208, 223, 236, 667],   // optional footer row
  "grandTotal": 667                        // optional
}
```
`values[i]` aligns to `columns[i]`. Paginated over `rows`.

### 4.4 `line_chart` (line / area)

```jsonc
"data": {
  "labels": ["Jan","Feb","Mar","Apr","May","Jun"],
  "series": [
    { "name": "Deposits", "data": [40,42,45,48,51,55], "area": true },
    { "name": "Loans",    "data": [30,33,31,36,39,41] }
  ]
}
```
`options`: `area` (bool, default fill first series only via per-series `area`), `stacked`, `valueFormat`.

### 4.5 `bar_chart`

```jsonc
"data": {
  "labels": ["Retail","SME","Corporate","Treasury"],
  "series": [ { "name": "Revenue", "data": [320,210,540,180] } ]
}
```
`options`: `orientation`, `colors`, `valueFormat`.

### 4.6 `stacked_bar_chart`

Same `data` shape as `bar_chart`, but ≥2 series stacked.
```jsonc
"data": {
  "labels": ["Q1","Q2","Q3","Q4"],
  "series": [
    { "name": "Retail",    "data": [120,130,140,150] },
    { "name": "SME",       "data": [ 80, 85, 90, 95] },
    { "name": "Corporate", "data": [200,210,220,230] }
  ]
}
```

### 4.7 `pie_chart` (pie / donut)

```jsonc
"data": {
  "segments": [
    { "label": "Retail",    "value": 45 },
    { "label": "SME",       "value": 25 },
    { "label": "Corporate", "value": 20 },
    { "label": "Treasury",  "value": 10 }
  ]
}
```
`options`: `donut` (bool), `showPercentage` (bool, default true), `colors`.

### 4.8 `waterfall_chart`

```jsonc
"data": {
  "items": [
    { "label": "Opening",   "value": 1000, "type": "total" },
    { "label": "New Loans", "value":  350, "type": "increase" },
    { "label": "Repaid",    "value": -180, "type": "decrease" },
    { "label": "Write-off", "value":  -40, "type": "decrease" },
    { "label": "Closing",   "type": "total" }             // value computed if omitted
  ]
}
```
`type`: `"increase" | "decrease" | "total"`. `total` = absolute pillar from zero;
`increase`/`decrease` = floating deltas. `options.colors` may be
`{ "increase": "...", "decrease": "...", "total": "..." }` or a 3-tuple array.

### 4.9 `scatter_plot`

```jsonc
"data": {
  "xLabel": "Risk score",
  "yLabel": "Exposure (Cr)",
  "series": [
    { "name": "Retail", "points": [
        { "x": 12, "y": 3.4, "r": 6, "label": "Dhaka" },   // r optional → bubble
        { "x": 18, "y": 5.1, "label": "Chattogram" }
    ] }
  ]
}
```
`options`: `bubble` (auto if any point has `r`), `colors`, `valueFormat`.

### 4.10 `sankey_diagram`

```jsonc
"data": {
  "nodes": [                                  // optional; ids inferred from links if absent
    { "id": "deposits", "label": "Deposits" },
    { "id": "loans",    "label": "Loans" },
    { "id": "reserve",  "label": "Reserve" }
  ],
  "links": [
    { "source": "deposits", "target": "loans",   "value": 700 },
    { "source": "deposits", "target": "reserve", "value": 300 }
  ]
}
```
`options.colors` maps node id → colour (falls back to palette by node index).

### 4.11 `gauge_chart`

```jsonc
"data": {
  "value": 72,
  "min": 0,
  "max": 100,
  "unit": "%",
  "label": "Capital Adequacy",                // optional (falls back to title)
  "thresholds": [                             // optional coloured zones, ascending
    { "upTo": 40,  "color": "danger" },
    { "upTo": 70,  "color": "warn"   },
    { "upTo": 100, "color": "success" }
  ]
}
```
`color` accepts a semantic token name (`danger|warn|success|accent`) **or** any CSS
colour. If `thresholds` omitted, a single accent arc is drawn. `options.colors`
overrides zone colours in order.

### 4.12 `map`

Two modes discriminated by `data.mode`.

**Choropleth** (`react-simple-maps`):
```jsonc
"data": {
  "mode": "choropleth",
  "geoUrl": "https://.../bd-districts.topojson",  // TopoJSON/GeoJSON URL or inline object
  "idKey": "properties.id",       // path in each geography feature to match `regions[].id`
  "valueLabel": "Deposits",
  "regions": [
    { "id": "BD-13", "name": "Dhaka",      "value": 4200 },
    { "id": "BD-20", "name": "Chattogram", "value": 3100 }
  ]
}
```

**Points** (`react-leaflet`):
```jsonc
"data": {
  "mode": "points",
  "center": [23.78, 90.40],
  "zoom": 7,
  "points": [
    { "lat": 23.78, "lng": 90.40, "label": "Dhaka HQ",    "value": 1250 },
    { "lat": 22.35, "lng": 91.83, "label": "Chattogram",  "value": 890 }
  ]
}
```
`options`: `colors` (choropleth scale endpoints `[low, high]`), `height`, `valueFormat`.

> **Note — the one exception to “everything is Chart.js”.** Maps use
> `react-simple-maps` (choropleth) and `react-leaflet` (point maps); they are
> lazy-loaded with `ssr:false`. Leaflet point maps require network tiles.

---

## 5. State & error contract (all types)

| State         | Trigger                                              | Render                                                    |
| ------------- | ---------------------------------------------------- | --------------------------------------------------------- |
| **Loading**   | `data == null` or `options.loading === true`         | Skeleton/spinner sized to the component.                  |
| **Empty**     | Structurally valid but no rows/points/segments       | Friendly “No data to display” panel.                      |
| **Malformed** | Required fields missing/wrong type; render throws    | Inline error card (never a blank screen / thrown crash).  |

Components validate their own `data` and degrade gracefully — a bad `delta` on a
KPI card still shows the value; a missing series still renders axes.
