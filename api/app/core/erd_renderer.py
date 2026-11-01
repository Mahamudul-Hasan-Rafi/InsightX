"""
app/core/erd_renderer.py
─────────────────────────
The `@schema-exploration` relationship diagram (ERD style) for the "Save as
Insight" PDF — the same picture the chat shows under the relationships table
(web/app/component/insight/SchemaRelationshipDiagram.tsx), drawn as native
ReportLab vector graphics instead of SVG.

WHY A PORT AND NOT A SCREENSHOT. The report is built server-side in one
blocking request with no browser involved (see report_generator.py's module
docstring), so the frontend's SVG is not available. A vector Drawing also
stays sharp when the PDF is zoomed or printed, which a rasterised PNG would
not, and needs no new dependency (ReportLab is already how the report is
built).

THE LAYOUT is a line-by-line port of web/lib/utils/erd-layout.utils.ts, so the
PDF and the chat agree on where every table sits. In short:

  1. Boxes — one per table that takes part in a relationship; the joined
     columns are always shown (highlighted), then other columns up to
     MAX_ROWS, the rest collapse into "+N more".
  2. Layers by breadth-first distance from the answer's "primary" tables
     (then the most-connected). Two joined tables are never more than ONE
     layer apart in an undirected BFS, so every line runs between
     neighbouring columns of boxes and never through a box.
  3. Order within a layer: one barycenter pass (average position of each
     table's neighbours in the previous layer) to cut crossings.
  4. Vertical placement: each table level with the tables it joins to on its
     left, pushed down only as far as needed to clear the box above.
  5. Lines are orthogonal through a vertical "lane" in the gap between two
     layers, one lane per line, ordered by order_lanes() so two lines never
     share a horizontal segment. A join within one layer loops through the
     gap on the right.
  6. Ends: crow's-foot — a bar for "one", three prongs for "many", nothing
     for unknown cardinality. Inferred (value-overlap) joins are dashed.

Only the validated, stored answer is drawn (ChatMessage.schema_exploration):
every table, column, key flag and relationship already passed the schema
exploration validator and the caller's access scope when the turn ran. This
module adds no facts — it only positions what is there.

Geometry is in PDF points at "native" size and the whole drawing is then
scaled down uniformly to fit the page frame, never up.
"""
from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Optional

from reportlab.graphics.shapes import Drawing, Group, Line, PolyLine, Rect, String
from reportlab.lib import colors
from reportlab.pdfbase.pdfmetrics import stringWidth

logger = logging.getLogger(__name__)

# ── Geometry (points at native size) ─────────────────────────────────────────
# Smaller than the chat's SVG units (236px boxes) because a letter page frame
# is ~504pt wide: at these sizes three layers fit at ~89% scale (row text ~6.2pt).
BOX_WIDTH = 150.0
HEADER_HEIGHT = 17.0
ROW_HEIGHT = 12.5
BOTTOM_PADDING = 3.0
LAYER_GAP = 52.0          # minimum horizontal gap between two columns of boxes
LANE_SPACING = 6.0        # extra gap width per additional line in a crowded gap
NODE_GAP = 14.0           # vertical gap between boxes in one layer
PAD = 8.0
MAX_ROWS = 6              # joined columns always, then others up to this total
LANE_INSET = 15.0         # distance of the outermost lane from a box edge (room for the crow's foot)

HEADER_FONT = ("Helvetica-Bold", 8.0)
ROW_FONT = ("Helvetica", 7.0)
TYPE_FONT = ("Helvetica", 6.0)
BADGE_FONT = ("Helvetica-Bold", 5.5)

# ── Colours ──────────────────────────────────────────────────────────────────
# The report's own palette (report_generator.py uses the same grays for its
# tables); brand blue only for the answer's primary tables and the join lines,
# mirroring the chat's "gray interface, blue where it means something" rule.
_BRAND = colors.HexColor("#2062AF")
_BRAND_SOFT = colors.HexColor("#DBE3F2")
_INK = colors.HexColor("#1C2637")
_MUTED = colors.HexColor("#6b7280")
_FAINT = colors.HexColor("#9ca3af")
_BORDER = colors.HexColor("#d1d5db")
_HEADER_GRAY = colors.HexColor("#f3f4f6")
_LINKED_ROW = colors.HexColor("#eef3fb")
_PII = colors.HexColor("#b91c1c")
_WHITE = colors.white

# relationship_type is written from the FROM table's point of view.
_END_KINDS: dict[str, tuple[str, str]] = {
    "many-to-one": ("many", "one"),
    "one-to-many": ("one", "many"),
    "one-to-one": ("one", "one"),
    "many-to-many": ("many", "many"),
}
_KIND_RANK = {"primary": 0, "supporting": 1, "related": 2}


def _up(value: Any) -> str:
    return str(value or "").upper()


@dataclass
class _Column:
    name: str
    data_type: Optional[str]
    is_pk: bool
    is_fk: bool
    is_pii: bool
    linked: bool          # takes part in a drawn relationship


@dataclass
class _Node:
    id: str               # upper-cased table name — the identity used in the layout
    name: str
    kind: str             # primary | supporting | related (only reached through a relationship)
    columns: list[_Column]
    hidden: int
    layer: int = 0
    x: float = 0.0
    y: float = 0.0        # TOP of the box, measured downward (flipped when drawn)
    height: float = 0.0


@dataclass
class _Rel:
    from_table: str
    from_column: str
    to_table: str
    to_column: str
    relationship_type: str
    inferred: bool


@dataclass
class _End:
    x: float
    y: float
    outward: int          # +1 the line leaves the box to the right, -1 to the left
    kind: str             # one | many | none


@dataclass
class _Edge:
    points: list[tuple[float, float]]
    start: _End
    end: _End
    inferred: bool


@dataclass
class ErdLayout:
    nodes: list[_Node] = field(default_factory=list)
    edges: list[_Edge] = field(default_factory=list)
    width: float = 0.0
    height: float = 0.0


# ─────────────────────────────────────────────────────────────────────────────
# Input — tolerant of older or partial stored payloads
# ─────────────────────────────────────────────────────────────────────────────

def _relationships(payload: dict) -> list[_Rel]:
    out: list[_Rel] = []
    for r in payload.get("relationships") or []:
        if not isinstance(r, dict):
            continue
        ft, fc, tt, tc = (str(r.get(k) or "").strip() for k in ("from_table", "from_column", "to_table", "to_column"))
        if not (ft and fc and tt and tc):
            continue
        out.append(_Rel(ft, fc, tt, tc, str(r.get("relationship_type") or "unknown"),
                        inferred=r.get("source") == "inferred"))
    return out


# ─────────────────────────────────────────────────────────────────────────────
# 1. Boxes
# ─────────────────────────────────────────────────────────────────────────────

def _build_nodes(tables: list[dict], rels: list[_Rel]) -> dict[str, _Node]:
    table_by_id = {_up(t.get("table_name")): t for t in tables if isinstance(t, dict) and t.get("table_name")}

    # Every table that takes part in a relationship, with the columns it joins
    # on. Tables of the answer that relate to nothing stay out of the diagram
    # (the report lists them in "Schema details" above it).
    names: dict[str, str] = {}
    joined: dict[str, dict[str, str]] = {}
    for r in rels:
        for table, column in ((r.from_table, r.from_column), (r.to_table, r.to_column)):
            tid = _up(table)
            names.setdefault(tid, (table_by_id.get(tid) or {}).get("table_name") or table)
            joined.setdefault(tid, {}).setdefault(_up(column), column)

    def key_rank(c: _Column) -> int:
        return 0 if c.is_pk else 1 if c.is_fk else 2

    nodes: dict[str, _Node] = {}
    for tid, name in names.items():
        table = table_by_id.get(tid)
        cols = [c for c in (table or {}).get("columns") or [] if isinstance(c, dict) and c.get("column_name")]
        meta = {_up(c["column_name"]): c for c in cols}

        # Column facts come ONLY from the stored answer; a joined column the
        # answer did not describe is drawn by name, without guessed badges.
        def to_column(column_name: str, linked: bool) -> _Column:
            m = meta.get(_up(column_name)) or {}
            return _Column(
                name=str(m.get("column_name") or column_name),
                data_type=m.get("data_type"),
                is_pk=bool(m.get("is_primary_key")),
                is_fk=bool(m.get("is_foreign_key")),
                is_pii=bool(m.get("is_pii")),
                linked=linked,
            )

        joined_cols = joined.get(tid, {})
        linked = sorted((to_column(c, True) for c in joined_cols.values()), key=key_rank)
        # sorted() is stable: keeps the answer's own column order within a rank.
        others = sorted((to_column(c["column_name"], False) for c in cols if _up(c["column_name"]) not in joined_cols),
                        key=key_rank)
        room = max(0, MAX_ROWS - len(linked))
        shown = linked + others[:room]
        hidden = max(0, len(others) - room)
        kind = ("primary" if table.get("relevance") == "primary" else "supporting") if table else "related"
        nodes[tid] = _Node(
            id=tid, name=str(name), kind=kind, columns=shown, hidden=hidden,
            height=HEADER_HEIGHT + len(shown) * ROW_HEIGHT + (ROW_HEIGHT if hidden else 0) + BOTTOM_PADDING,
        )
    return nodes


# ─────────────────────────────────────────────────────────────────────────────
# 2. Layers (BFS) and order within a layer (barycenter)
# ─────────────────────────────────────────────────────────────────────────────

def _assign_layers(nodes: dict[str, _Node], rels: list[_Rel]) -> tuple[list[list[_Node]], dict[str, set[str]]]:
    adj: dict[str, set[str]] = {tid: set() for tid in nodes}
    for r in rels:
        a, b = _up(r.from_table), _up(r.to_table)
        if a != b and a in adj and b in adj:
            adj[a].add(b)
            adj[b].add(a)

    insertion = list(nodes)
    roots = sorted(insertion, key=lambda t: (_KIND_RANK[nodes[t].kind], -len(adj[t]), insertion.index(t)))

    # One BFS per connected component; every component starts at layer 0.
    visit: list[str] = []
    layer_of: dict[str, int] = {}
    for root in roots:
        if root in layer_of:
            continue
        layer_of[root] = 0
        queue = deque([root])
        while queue:
            n = queue.popleft()
            visit.append(n)
            # Sorted for determinism (Python sets have no stable order).
            for m in sorted(adj[n], key=insertion.index):
                if m not in layer_of:
                    layer_of[m] = layer_of[n] + 1
                    queue.append(m)

    layers: list[list[_Node]] = [[] for _ in range(max(layer_of.values(), default=0) + 1)]
    for tid in visit:
        node = nodes[tid]
        node.layer = layer_of[tid]
        layers[node.layer].append(node)

    # Barycenter: each table near the average position of its neighbours in
    # the layer to its left. Ties keep BFS order, so the result is stable.
    visit_index = {tid: i for i, tid in enumerate(visit)}
    for k in range(1, len(layers)):
        prev = {n.id: i for i, n in enumerate(layers[k - 1])}

        def bary(n: _Node) -> float:
            ps = [prev[m] for m in adj[n.id] if m in prev]
            return sum(ps) / len(ps) if ps else float("inf")

        layers[k].sort(key=lambda n: (bary(n), visit_index[n.id]))
    return layers, adj


# ─────────────────────────────────────────────────────────────────────────────
# 3. Lines
# ─────────────────────────────────────────────────────────────────────────────

def _row_y(node: _Node, column: str) -> float:
    """Vertical centre of a column's row, or of the header when the column is not shown."""
    for i, c in enumerate(node.columns):
        if _up(c.name) == _up(column):
            return node.y + HEADER_HEIGHT + i * ROW_HEIGHT + ROW_HEIGHT / 2
    return node.y + HEADER_HEIGHT / 2


@dataclass
class _Pending:
    rel: _Rel
    a: _Node
    b: _Node
    ya: float
    yb: float
    gap: int
    left_ys: list[float]    # rows on the box LEFT of the gap the line attaches to (two for a loop)
    right_ys: list[float]   # rows on the box RIGHT of the gap (none for a loop)


def order_lanes(group: list[_Pending]) -> list[_Pending]:
    """
    Left-to-right lane order for the lines in one gap — erd-layout.utils.ts's
    orderLanes. Base order: by the top of each line's vertical span. On top of
    it ONE hard rule, because breaking it makes two lines run along the same
    horizontal segment (which reads as one line):

        if line i leaves the LEFT side at height y and line j reaches the
        RIGHT side at that same height, i's lane must be left of j's.

    Applied as a topological order over the base order; an unsatisfiable cycle
    falls back to the base order.
    """
    def same(a: float, b: float) -> bool:
        return abs(a - b) < 1

    base = sorted(group, key=lambda p: (min(p.left_ys + p.right_ys), max(p.left_ys + p.right_ys)))
    n = len(base)
    after: list[list[int]] = [[] for _ in range(n)]
    indegree = [0] * n
    for i in range(n):
        for j in range(n):
            if i != j and any(same(y, z) for y in base[i].left_ys for z in base[j].right_ys):
                after[i].append(j)
                indegree[j] += 1
    placed = [False] * n
    out: list[_Pending] = []
    while len(out) < n:
        pick = next((i for i in range(n) if not placed[i] and indegree[i] == 0), None)
        if pick is None:          # a cycle: lowest base index outright
            pick = placed.index(False)
        placed[pick] = True
        out.append(base[pick])
        for j in after[pick]:
            indegree[j] -= 1
    return out


def layout(payload: Optional[dict]) -> Optional[ErdLayout]:
    """Position the stored answer's tables and joins. None when there is nothing to draw."""
    if not isinstance(payload, dict):
        return None
    rels = _relationships(payload)
    if not rels:
        return None
    tables = [t for t in payload.get("tables") or [] if isinstance(t, dict)]
    nodes = _build_nodes(tables, rels)
    layers, adj = _assign_layers(nodes, rels)

    # Vertical placement — level with the joined tables on the left, pushed
    # down only as far as needed to clear the box above. (Centring every
    # layer instead left hub tables floating far down a tall canvas.)
    for k, layer in enumerate(layers):
        cursor = PAD
        for n in layer:
            desired = PAD
            if k > 0:
                centres = [nodes[m].y + nodes[m].height / 2 for m in adj[n.id] if nodes[m].layer == k - 1]
                if centres:
                    desired = sum(centres) / len(centres) - n.height / 2
            n.y = max(desired, cursor)
            cursor = n.y + n.height + NODE_GAP
    content_bottom = max(n.y + n.height for n in nodes.values())

    # Which gap each line runs through — gap g lies between layer g and g+1.
    pending: list[_Pending] = []
    for r in rels:
        a, b = nodes[_up(r.from_table)], nodes[_up(r.to_table)]
        ya, yb = _row_y(a, r.from_column), _row_y(b, r.to_column)
        if a.layer < b.layer:
            left, right = [ya], [yb]
        elif a.layer > b.layer:
            left, right = [yb], [ya]
        else:                     # same layer / self-join: both ends on the left box
            left, right = [ya, yb], []
        pending.append(_Pending(r, a, b, ya, yb, min(a.layer, b.layer), left, right))
    by_gap: dict[int, list[_Pending]] = {}
    for p in pending:
        by_gap.setdefault(p.gap, []).append(p)

    def gap_width(g: int) -> float:
        return max(LAYER_GAP, 2 * LANE_INSET + (len(by_gap.get(g, [None])) - 1) * LANE_SPACING)

    layer_x: list[float] = []
    x = PAD
    for k in range(len(layers)):
        layer_x.append(x)
        x += BOX_WIDTH + gap_width(k)
    for layer in layers:
        for n in layer:
            n.x = layer_x[n.layer]

    edges: list[_Edge] = []
    rightmost = layer_x[-1] + BOX_WIDTH
    for g, unordered in by_gap.items():
        group = order_lanes(unordered)
        lo = layer_x[g] + BOX_WIDTH + LANE_INSET
        hi = layer_x[g] + BOX_WIDTH + gap_width(g) - LANE_INSET
        for i, p in enumerate(group):
            lane_x = (lo + hi) / 2 if len(group) == 1 else lo + i * (hi - lo) / (len(group) - 1)
            rightmost = max(rightmost, lane_x + LANE_INSET)
            from_kind, to_kind = _END_KINDS.get(p.rel.relationship_type, ("none", "none"))
            if p.a.layer < p.b.layer:
                start = _End(p.a.x + BOX_WIDTH, p.ya, 1, from_kind)
                end = _End(p.b.x, p.yb, -1, to_kind)
            elif p.a.layer > p.b.layer:
                start = _End(p.a.x, p.ya, -1, from_kind)
                end = _End(p.b.x + BOX_WIDTH, p.yb, 1, to_kind)
            else:                 # loop out through the gap on the right
                start = _End(p.a.x + BOX_WIDTH, p.ya, 1, from_kind)
                end = _End(p.b.x + BOX_WIDTH, p.yb, 1, to_kind)
            edges.append(_Edge(
                points=[(start.x, start.y), (lane_x, start.y), (lane_x, end.y), (end.x, end.y)],
                start=start, end=end, inferred=p.rel.inferred,
            ))

    ordered_nodes = [n for layer in layers for n in layer]
    return ErdLayout(nodes=ordered_nodes, edges=edges, width=rightmost + PAD, height=content_bottom + PAD)


# ─────────────────────────────────────────────────────────────────────────────
# Drawing
# ─────────────────────────────────────────────────────────────────────────────

def _fit(text_: str, font: tuple[str, float], max_width: float) -> str:
    """Clip text with an ellipsis so it never runs past its box."""
    name, size = font
    if stringWidth(text_, name, size) <= max_width:
        return text_
    while text_ and stringWidth(text_ + "…", name, size) > max_width:
        text_ = text_[:-1]
    return text_ + "…"


def _marker(end: _End, flip, color) -> list:
    """Crow's foot against the box edge: a bar for one, three prongs for many."""
    x, y, o = end.x, end.y, end.outward
    if end.kind == "one":
        bx = x + o * 6.5
        return [Line(bx, flip(y - 4), bx, flip(y + 4), strokeColor=color, strokeWidth=0.8)]
    if end.kind == "many":
        tx = x + o * 8.5
        return [Line(tx, flip(y), x, flip(y + dy), strokeColor=color, strokeWidth=0.8) for dy in (-4, 0, 4)]
    return []


def render_erd_drawing(payload: Optional[dict], *, max_width: float, max_height: float) -> Optional[Drawing]:
    """
    The relationship diagram as a ReportLab Drawing (a flowable), scaled down
    to fit `max_width` x `max_height` points, or None when the answer has no
    relationships. Never raises for a malformed payload — a report must not
    fail to save because of a picture; it logs and returns None instead.
    """
    try:
        lay = layout(payload)
    except Exception as exc:              # defensive: old/partial payloads
        logger.warning("ERD layout failed (%s) — report keeps the relationship list only.", type(exc).__name__)
        return None
    if lay is None or not lay.nodes:
        return None

    H = lay.height

    def flip(y: float) -> float:
        # Layout y grows downward; PDF y grows upward from the bottom.
        return H - y

    g = Group()

    # Lines first, so boxes sit on top of their own line ends.
    for e in lay.edges:
        pts: list[float] = []
        for px, py in e.points:
            pts.extend([px, flip(py)])
        g.add(PolyLine(pts, strokeColor=_BRAND, strokeWidth=0.8,
                       strokeDashArray=[3, 2] if e.inferred else None))
        for shape in _marker(e.start, flip, _BRAND) + _marker(e.end, flip, _BRAND):
            g.add(shape)

    for n in lay.nodes:
        top = flip(n.y)
        related = n.kind == "related"
        # Box outline: a dashed outline for a table that is only the far end
        # of a relationship (not itself part of the answer), as in the chat.
        g.add(Rect(n.x, top - n.height, BOX_WIDTH, n.height, fillColor=_WHITE,
                   strokeColor=_FAINT if related else _BORDER, strokeWidth=0.7,
                   strokeDashArray=[2, 2] if related else None))
        # Header — brand blue for the answer's primary tables, gray otherwise.
        primary = n.kind == "primary"
        g.add(Rect(n.x, top - HEADER_HEIGHT, BOX_WIDTH, HEADER_HEIGHT,
                   fillColor=_BRAND if primary else _HEADER_GRAY, strokeColor=None))
        g.add(String(n.x + 5, top - HEADER_HEIGHT + 5, _fit(n.name, HEADER_FONT, BOX_WIDTH - 10),
                     fontName=HEADER_FONT[0], fontSize=HEADER_FONT[1],
                     fillColor=_WHITE if primary else _INK))

        for i, c in enumerate(n.columns):
            row_top = top - HEADER_HEIGHT - i * ROW_HEIGHT
            baseline = row_top - ROW_HEIGHT + 3.5
            if c.linked:
                # Joined columns shaded, so the reader sees what each line attaches to.
                g.add(Rect(n.x + 0.5, row_top - ROW_HEIGHT, BOX_WIDTH - 1, ROW_HEIGHT,
                           fillColor=_LINKED_ROW, strokeColor=None))
            cursor = n.x + 5
            for badge, on in (("PK", c.is_pk), ("FK", c.is_fk)):
                if on:
                    g.add(String(cursor, baseline, badge, fontName=BADGE_FONT[0], fontSize=BADGE_FONT[1],
                                 fillColor=_BRAND))
                    cursor += stringWidth(badge, *BADGE_FONT) + 3
            type_text = _fit(str(c.data_type or ""), TYPE_FONT, 48) if c.data_type else ""
            type_w = stringWidth(type_text, *TYPE_FONT) if type_text else 0
            pii_w = stringWidth("PII", *BADGE_FONT) + 4 if c.is_pii else 0
            name_room = n.x + BOX_WIDTH - 5 - type_w - pii_w - 4 - cursor
            g.add(String(cursor, baseline, _fit(c.name, ROW_FONT, max(name_room, 12)),
                         fontName=ROW_FONT[0], fontSize=ROW_FONT[1], fillColor=_INK))
            right = n.x + BOX_WIDTH - 5
            if type_text:
                g.add(String(right - type_w, baseline, type_text, fontName=TYPE_FONT[0], fontSize=TYPE_FONT[1],
                             fillColor=_MUTED))
                right -= type_w + 4
            if c.is_pii:
                g.add(String(right - stringWidth("PII", *BADGE_FONT), baseline, "PII",
                             fontName=BADGE_FONT[0], fontSize=BADGE_FONT[1], fillColor=_PII))
        if n.hidden:
            row_top = top - HEADER_HEIGHT - len(n.columns) * ROW_HEIGHT
            g.add(String(n.x + 5, row_top - ROW_HEIGHT + 3.5, f"+{n.hidden} more",
                         fontName=TYPE_FONT[0], fontSize=TYPE_FONT[1], fillColor=_FAINT))

    # Uniform scale to the frame; never enlarged past native size.
    scale = min(1.0, max_width / lay.width, max_height / lay.height)
    g.transform = (scale, 0, 0, scale, 0, 0)
    drawing = Drawing(lay.width * scale, lay.height * scale)
    drawing.add(g)
    return drawing


ERD_LEGEND = (
    "Solid line = declared relationship (foreign key or human-declared); dashed = inferred from "
    "data overlap and reviewed. Bar = one, three prongs = many. Shaded rows are the joined "
    "columns; blue headers are the answer's primary tables; dashed boxes are tables reached "
    "only through a relationship."
)


def edge_count(payload: Optional[dict]) -> int:
    """Relationships the diagram would draw — for tests and logs."""
    return len(_relationships(payload)) if isinstance(payload, dict) else 0


__all__ = ["ERD_LEGEND", "edge_count", "layout", "order_lanes", "render_erd_drawing"]
