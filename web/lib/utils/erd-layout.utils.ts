/**
 * lib/utils/erd-layout.utils.ts
 * ──────────────────────────────
 * Pure layout for the `@schema-exploration` relationship diagram (ERD-style:
 * one box per table, one row per column, a line from the exact column on one
 * table to the exact column on the other, crow's-foot ends for cardinality).
 *
 * Kept out of the component so the geometry can be read (and reasoned about)
 * without any React around it. No library: the app has no graph-layout
 * dependency, and the diagrams here are small (the backend caps an answer at
 * a few dozen tables), so a simple layered layout is enough.
 *
 * THE LAYOUT, AND WHY IT NEVER DRAWS A LINE THROUGH A BOX
 *   1. Layers by breadth-first distance, starting from the "primary" tables
 *      of the answer (then the most-connected ones). In an undirected BFS two
 *      joined tables are never more than ONE layer apart — so every line is
 *      either between neighbouring columns of boxes or within one column.
 *      That is the property that keeps lines out of boxes without a router.
 *   2. Within a layer, tables are ordered by the average position of their
 *      neighbours in the previous layer (one barycenter pass) — the classic
 *      cheap way to cut down on crossings.
 *   3. Lines are orthogonal: out of the column's row, along to a vertical
 *      "lane" in the gap between the two layers, across, and in. Each line in
 *      a gap gets its own lane so vertical segments never sit on top of each
 *      other; a gap widens when it has many lines. A join between two tables
 *      in the SAME layer (or a table joined to itself) loops through the gap
 *      on the right of that layer.
 */

import type {
  SchemaRelationship,
  SchemaRelationshipType,
  SchemaTable,
} from "@/lib/types/interface/features/chat.interface";

/** Geometry constants, in SVG user units (= CSS px at actual size). */
export const ERD = {
  boxWidth: 236,
  headerHeight: 28,
  rowHeight: 20,
  bottomPadding: 4,
  /** Minimum horizontal gap between two columns of boxes. */
  layerGap: 112,
  /** Extra width per additional line in a crowded gap. */
  laneSpacing: 9,
  nodeGap: 24,
  pad: 16,
  /**
   * Rows per box: the joined columns always, then others up to this total; the
   * rest collapse into "+N more". Kept small on purpose — the table cards above
   * the diagram already list every column; the diagram is about the joins.
   */
  maxRows: 6,
  /** Distance of the outermost lane from a box edge — room for the crow's foot. */
  laneInset: 24,
} as const;

export type ErdEndKind = "one" | "many" | "none";
/** primary/supporting = a table of the answer; related = only reached through a relationship. */
export type ErdNodeKind = "primary" | "supporting" | "related";

export interface ErdColumn {
  name: string;
  dataType: string | null;
  isPk: boolean;
  isFk: boolean;
  isPii: boolean;
  /** Takes part in a drawn relationship (always shown, highlighted). */
  linked: boolean;
}

export interface ErdNode {
  /** Upper-cased table name — the identity used everywhere in the layout. */
  id: string;
  name: string;
  kind: ErdNodeKind;
  columns: ErdColumn[];
  hiddenColumns: number;
  layer: number;
  x: number;
  y: number;
  height: number;
}

export interface ErdEnd {
  x: number;
  y: number;
  /** +1 when the line leaves the box to the right, -1 to the left. */
  outward: 1 | -1;
  kind: ErdEndKind;
}

export interface ErdEdge {
  id: string;
  fromId: string;
  toId: string;
  relationshipType: SchemaRelationshipType;
  source: "declared" | "inferred";
  /** Tooltip / accessible text: "ACCOUNTS.BR_CD → BRANCH.BR_CD · many-to-one · declared". */
  label: string;
  /** SVG path data of the line itself (markers are drawn separately). */
  path: string;
  start: ErdEnd;
  end: ErdEnd;
}

export interface ErdLayout {
  nodes: ErdNode[];
  edges: ErdEdge[];
  width: number;
  height: number;
}

// relationship_type is written from the FROM table's point of view.
const END_KINDS: Record<SchemaRelationshipType, [ErdEndKind, ErdEndKind]> = {
  "many-to-one": ["many", "one"],
  "one-to-many": ["one", "many"],
  "one-to-one": ["one", "one"],
  "many-to-many": ["many", "many"],
  unknown: ["none", "none"],
};

const KIND_RANK: Record<ErdNodeKind, number> = { primary: 0, supporting: 1, related: 2 };

const up = (s: string | null | undefined) => (s ?? "").toUpperCase();
const round = (n: number) => Math.round(n * 10) / 10;

// ─────────────────────────────────────────────────────────────────────────────
// 1. Boxes
// ─────────────────────────────────────────────────────────────────────────────

function buildNodes(tables: SchemaTable[], relationships: SchemaRelationship[]): Map<string, ErdNode> {
  const tableById = new Map(tables.map((t) => [up(t.table_name), t]));

  // Every table that takes part in a relationship, with the columns it joins
  // on. Tables of the answer that relate to nothing are left out of the
  // diagram (they still have their card above it).
  const names = new Map<string, string>();
  const joined = new Map<string, Map<string, string>>();
  for (const r of relationships) {
    for (const [table, column] of [
      [r.from_table, r.from_column],
      [r.to_table, r.to_column],
    ] as const) {
      const id = up(table);
      if (!names.has(id)) names.set(id, tableById.get(id)?.table_name ?? table);
      const cols = joined.get(id) ?? new Map<string, string>();
      if (!cols.has(up(column))) cols.set(up(column), column);
      joined.set(id, cols);
    }
  }

  const keyRank = (c: ErdColumn) => (c.isPk ? 0 : c.isFk ? 1 : 2);
  const nodes = new Map<string, ErdNode>();
  for (const [id, name] of names) {
    const table = tableById.get(id);
    const meta = new Map((table?.columns ?? []).map((c) => [up(c.column_name), c]));
    // Column facts come ONLY from the validated answer; a joined column the
    // answer did not describe is drawn by name, without guessed key badges.
    const toColumn = (columnName: string, linked: boolean): ErdColumn => {
      const m = meta.get(up(columnName));
      return {
        name: m?.column_name ?? columnName,
        dataType: m?.data_type ?? null,
        isPk: !!m?.is_primary_key,
        isFk: !!m?.is_foreign_key,
        isPii: !!m?.is_pii,
        linked,
      };
    };
    const joinedCols = joined.get(id) ?? new Map<string, string>();
    const linked = [...joinedCols.values()].map((c) => toColumn(c, true)).sort((a, b) => keyRank(a) - keyRank(b));
    const others = (table?.columns ?? [])
      .filter((c) => !joinedCols.has(up(c.column_name)))
      .map((c) => toColumn(c.column_name, false))
      .sort((a, b) => keyRank(a) - keyRank(b));   // stable: keeps the answer's order within a rank
    const room = Math.max(0, ERD.maxRows - linked.length);
    const shown = [...linked, ...others.slice(0, room)];
    const hidden = Math.max(0, others.length - room);

    nodes.set(id, {
      id,
      name,
      kind: table ? (table.relevance === "primary" ? "primary" : "supporting") : "related",
      columns: shown,
      hiddenColumns: hidden,
      layer: 0,
      x: 0,
      y: 0,
      height:
        ERD.headerHeight + shown.length * ERD.rowHeight + (hidden ? ERD.rowHeight : 0) + ERD.bottomPadding,
    });
  }
  return nodes;
}

// ─────────────────────────────────────────────────────────────────────────────
// 2. Layers (BFS) and order within a layer (barycenter)
// ─────────────────────────────────────────────────────────────────────────────

function assignLayers(
  nodes: Map<string, ErdNode>,
  relationships: SchemaRelationship[],
): { layers: ErdNode[][]; adj: Map<string, Set<string>> } {
  const adj = new Map<string, Set<string>>();
  for (const id of nodes.keys()) adj.set(id, new Set());
  for (const r of relationships) {
    const a = up(r.from_table);
    const b = up(r.to_table);
    if (a !== b && adj.has(a) && adj.has(b)) {
      adj.get(a)!.add(b);
      adj.get(b)!.add(a);
    }
  }

  const insertion = [...nodes.keys()];
  const roots = [...insertion].sort(
    (a, b) =>
      KIND_RANK[nodes.get(a)!.kind] - KIND_RANK[nodes.get(b)!.kind] ||
      adj.get(b)!.size - adj.get(a)!.size ||
      insertion.indexOf(a) - insertion.indexOf(b),
  );

  // One BFS per connected component; every component starts at layer 0.
  const visit: string[] = [];
  const layerOf = new Map<string, number>();
  for (const root of roots) {
    if (layerOf.has(root)) continue;
    layerOf.set(root, 0);
    const queue = [root];
    while (queue.length) {
      const n = queue.shift()!;
      visit.push(n);
      for (const m of adj.get(n)!) {
        if (!layerOf.has(m)) {
          layerOf.set(m, layerOf.get(n)! + 1);
          queue.push(m);
        }
      }
    }
  }

  const layerCount = Math.max(0, ...layerOf.values()) + 1;
  const layers: ErdNode[][] = Array.from({ length: layerCount }, () => []);
  for (const id of visit) {
    const node = nodes.get(id)!;
    node.layer = layerOf.get(id)!;
    layers[node.layer].push(node);
  }

  // Barycenter: place each table near the average position of its neighbours
  // in the layer to its left. Ties keep BFS order, so the result is stable.
  const visitIndex = new Map(visit.map((id, i) => [id, i]));
  for (let k = 1; k < layers.length; k++) {
    const prev = new Map(layers[k - 1].map((n, i) => [n.id, i]));
    const bary = (n: ErdNode) => {
      const ps = [...adj.get(n.id)!].filter((m) => prev.has(m)).map((m) => prev.get(m)!);
      return ps.length ? ps.reduce((s, p) => s + p, 0) / ps.length : Number.MAX_SAFE_INTEGER;
    };
    layers[k].sort((a, b) => bary(a) - bary(b) || visitIndex.get(a.id)! - visitIndex.get(b.id)!);
  }
  return { layers, adj };
}

// ─────────────────────────────────────────────────────────────────────────────
// 3. Lines
// ─────────────────────────────────────────────────────────────────────────────

/** Vertical centre of a column's row, or of the header when the column is not shown. */
function rowY(node: ErdNode, column: string): number {
  const i = node.columns.findIndex((c) => up(c.name) === up(column));
  if (i < 0) return node.y + ERD.headerHeight / 2;
  return node.y + ERD.headerHeight + i * ERD.rowHeight + ERD.rowHeight / 2;
}

/** One line waiting for a lane in a gap; ys are where it meets the gap's two sides. */
interface LaneCandidate {
  /** Rows on the box to the LEFT of the gap this line attaches to (two for a loop). */
  leftYs: number[];
  /** Rows on the box to the RIGHT of the gap (none for a loop). */
  rightYs: number[];
}

/**
 * Left-to-right lane order for the lines in one gap.
 *
 * Base order: by the top of each line's vertical span (lines fan out rather
 * than tangle). On top of that ONE hard rule, because breaking it makes two
 * different lines run along the same horizontal pixels — which reads as one
 * line and is the single worst thing an ERD can do:
 *
 *   if line i leaves the LEFT side at height y and line j reaches the RIGHT
 *   side at that same height, i's lane must be left of j's.
 *
 * i's horizontal piece then spans [left edge, lane i] and j's spans [lane j,
 * right edge] — disjoint. Seen on a real layout: a table placed level with
 * its neighbour put a solid join and a dashed inferred join on one segment.
 * Applied as a topological order over the base order; an unsatisfiable cycle
 * (two lines swapping the same two heights) falls back to the base order.
 */
export function orderLanes<T extends LaneCandidate>(group: T[]): T[] {
  const same = (a: number, b: number) => Math.abs(a - b) < 1;
  const base = [...group].sort(
    (p, q) =>
      Math.min(...p.leftYs, ...p.rightYs) - Math.min(...q.leftYs, ...q.rightYs) ||
      Math.max(...p.leftYs, ...p.rightYs) - Math.max(...q.leftYs, ...q.rightYs),
  );
  const n = base.length;
  const after: number[][] = Array.from({ length: n }, () => []);
  const indegree = new Array<number>(n).fill(0);
  for (let i = 0; i < n; i++) {
    for (let j = 0; j < n; j++) {
      if (i !== j && base[i].leftYs.some((y) => base[j].rightYs.some((z) => same(y, z)))) {
        after[i].push(j);
        indegree[j]++;
      }
    }
  }
  const placed = new Array<boolean>(n).fill(false);
  const out: T[] = [];
  while (out.length < n) {
    // Lowest base index among the lines with nothing left that must precede
    // them; if a cycle leaves none, the lowest base index outright.
    let pick = -1;
    for (let i = 0; i < n; i++) if (!placed[i] && indegree[i] === 0) { pick = i; break; }
    if (pick < 0) pick = placed.indexOf(false);
    placed[pick] = true;
    out.push(base[pick]);
    for (const j of after[pick]) indegree[j]--;
  }
  return out;
}

/** Orthogonal polyline with softly rounded corners. */
export function roundedOrthogonalPath(points: [number, number][], radius = 6): string {
  const pts: [number, number][] = [];
  for (const p of points) {
    const last = pts[pts.length - 1];
    if (!last || last[0] !== p[0] || last[1] !== p[1]) pts.push(p);
  }
  if (pts.length < 2) return "";
  let d = `M ${round(pts[0][0])} ${round(pts[0][1])}`;
  for (let i = 1; i < pts.length - 1; i++) {
    const [px, py] = pts[i - 1];
    const [cx, cy] = pts[i];
    const [nx, ny] = pts[i + 1];
    const d1 = Math.hypot(cx - px, cy - py);
    const d2 = Math.hypot(nx - cx, ny - cy);
    const r = Math.min(radius, d1 / 2, d2 / 2);
    const bx = cx - ((cx - px) / d1) * r;
    const by = cy - ((cy - py) / d1) * r;
    const ax = cx + ((nx - cx) / d2) * r;
    const ay = cy + ((ny - cy) / d2) * r;
    d += ` L ${round(bx)} ${round(by)} Q ${round(cx)} ${round(cy)} ${round(ax)} ${round(ay)}`;
  }
  const last = pts[pts.length - 1];
  return d + ` L ${round(last[0])} ${round(last[1])}`;
}

/**
 * Crow's-foot end marker, drawn against the box edge:
 *   one  — a bar across the line
 *   many — three prongs fanning into the box
 *   none — nothing (cardinality unknown)
 */
export function endMarkerPath(end: ErdEnd): string {
  const { x, y, outward: o, kind } = end;
  if (kind === "one") {
    const bx = round(x + o * 10);
    return `M ${bx} ${y - 6} L ${bx} ${y + 6}`;
  }
  if (kind === "many") {
    const tx = round(x + o * 13);
    return `M ${tx} ${y} L ${x} ${y - 6} M ${tx} ${y} L ${x} ${y} M ${tx} ${y} L ${x} ${y + 6}`;
  }
  return "";
}

// ─────────────────────────────────────────────────────────────────────────────
// Entry point
// ─────────────────────────────────────────────────────────────────────────────

export function layoutErd(tables: SchemaTable[], relationships: SchemaRelationship[]): ErdLayout | null {
  if (!relationships.length) return null;
  const nodes = buildNodes(tables, relationships);
  const { layers, adj } = assignLayers(nodes, relationships);
  const W = ERD.boxWidth;

  // Vertical placement. Layer 0 stacks from the top; every later table is
  // placed level with the average of the tables it joins to in the layer on
  // its left, pushed down only as far as it must be to clear the table above.
  // Measured on ORBHRM: centring every layer instead left a hub table (the
  // employee master, joined to four tall leave tables) floating halfway down
  // a 1,100px canvas with the top of the frame empty — and the frame scrolls,
  // so the top is what the reader sees first.
  for (let k = 0; k < layers.length; k++) {
    let cursor: number = ERD.pad;
    for (const n of layers[k]) {
      let desired: number = ERD.pad;
      if (k > 0) {
        const centres = [...adj.get(n.id)!]
          .map((id) => nodes.get(id)!)
          .filter((m) => m.layer === k - 1)
          .map((m) => m.y + m.height / 2);
        if (centres.length) desired = centres.reduce((s, c) => s + c, 0) / centres.length - n.height / 2;
      }
      n.y = round(Math.max(desired, cursor));
      cursor = n.y + n.height + ERD.nodeGap;
    }
  }
  const contentBottom = Math.max(...[...nodes.values()].map((n) => n.y + n.height));

  // Which gap each line runs through — the gap is index g = between layer g and g+1.
  type Pending = LaneCandidate & { r: SchemaRelationship; a: ErdNode; b: ErdNode; gap: number; ya: number; yb: number };
  const pending: Pending[] = relationships.map((r) => {
    const a = nodes.get(up(r.from_table))!;
    const b = nodes.get(up(r.to_table))!;
    const ya = rowY(a, r.from_column);
    const yb = rowY(b, r.to_column);
    // Where the line meets each side of its gap (see orderLanes).
    const sides =
      a.layer < b.layer ? { leftYs: [ya], rightYs: [yb] }
      : a.layer > b.layer ? { leftYs: [yb], rightYs: [ya] }
      : { leftYs: [ya, yb], rightYs: [] };   // same layer / self-join: both ends on the left box
    return { r, a, b, ya, yb, gap: a.layer <= b.layer ? a.layer : b.layer, ...sides };
  });
  const byGap = new Map<number, Pending[]>();
  for (const p of pending) byGap.set(p.gap, [...(byGap.get(p.gap) ?? []), p]);

  // Gap widths grow with the number of lines in them, then x positions follow.
  const gapWidth = (g: number) =>
    Math.max(ERD.layerGap, 2 * ERD.laneInset + ((byGap.get(g)?.length ?? 1) - 1) * ERD.laneSpacing);
  const layerX: number[] = [];
  let x = ERD.pad;
  for (let k = 0; k < layers.length; k++) {
    layerX[k] = x;
    x += W + gapWidth(k);
  }
  for (const ns of layers) for (const n of ns) n.x = layerX[n.layer];

  // Lanes: one per line in a gap, in orderLanes() order.
  const edges: ErdEdge[] = [];
  let rightmost = layerX[layers.length - 1] + W;
  for (const [g, unordered] of byGap) {
    const group = orderLanes(unordered);
    const lo = layerX[g] + W + ERD.laneInset;
    const hi = layerX[g] + W + gapWidth(g) - ERD.laneInset;
    group.forEach((p, i) => {
      const laneX = round(group.length === 1 ? (lo + hi) / 2 : lo + (i * (hi - lo)) / (group.length - 1));
      rightmost = Math.max(rightmost, laneX + ERD.laneInset);
      const [fromKind, toKind] = END_KINDS[p.r.relationship_type] ?? ["none", "none"];
      let start: ErdEnd;
      let end: ErdEnd;
      if (p.a.layer < p.b.layer) {
        start = { x: p.a.x + W, y: p.ya, outward: 1, kind: fromKind };
        end = { x: p.b.x, y: p.yb, outward: -1, kind: toKind };
      } else if (p.a.layer > p.b.layer) {
        start = { x: p.a.x, y: p.ya, outward: -1, kind: fromKind };
        end = { x: p.b.x + W, y: p.yb, outward: 1, kind: toKind };
      } else {
        // Same layer (or a self-join): loop out through the gap on the right.
        start = { x: p.a.x + W, y: p.ya, outward: 1, kind: fromKind };
        end = { x: p.b.x + W, y: p.yb, outward: 1, kind: toKind };
      }
      const r = p.r;
      edges.push({
        id: `${up(r.from_table)}.${up(r.from_column)}>${up(r.to_table)}.${up(r.to_column)}#${edges.length}`,
        fromId: p.a.id,
        toId: p.b.id,
        relationshipType: r.relationship_type,
        source: r.source,
        label: `${r.from_table}.${r.from_column} → ${r.to_table}.${r.to_column} · ${r.relationship_type} · ${r.source}`,
        path: roundedOrthogonalPath([
          [start.x, start.y],
          [laneX, start.y],
          [laneX, end.y],
          [end.x, end.y],
        ]),
        start,
        end,
      });
    });
  }

  return {
    nodes: layers.flat(),
    edges,
    width: Math.ceil(rightmost + ERD.pad),
    height: Math.ceil(contentBottom + ERD.pad),
  };
}
