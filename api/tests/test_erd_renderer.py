"""
tests/test_erd_renderer.py
───────────────────────────
The "Save as Insight" PDF's relationship diagram for `@schema-exploration`
turns (app/core/erd_renderer.py — a port of web/lib/utils/erd-layout.utils.ts).

The layout properties the chat's diagram relies on are asserted directly:
joined tables are at most one layer apart (so no line crosses a box), boxes
in a layer never overlap, joined columns are always shown, each line meets
the exact row of its column, two lines never share a horizontal segment, and
the drawing is scaled to the page frame. Plus: nothing to draw -> None, a
malformed stored payload never breaks the report, and the PDF carries it.
"""
from __future__ import annotations

from reportlab.graphics.shapes import Drawing

from app.core import erd_renderer
from app.core.report_generator import build_report_pdf


def _col(name, pk=False, fk=False, pii=False, data_type="NUMBER"):
    return {"column_name": name, "data_type": data_type, "is_primary_key": pk,
            "is_foreign_key": fk, "is_pii": pii}


def _rel(ft, fc, tt, tc, kind="many-to-one", source="declared"):
    return {"from_table": ft, "from_column": fc, "to_table": tt, "to_column": tc,
            "relationship_type": kind, "source": source, "explanation": ""}


PAYLOAD = {
    "tables": [
        {"table_name": "ACCOUNTS", "relevance": "primary",
         "columns": [_col("ACCT_NO", pk=True), _col("BR_CD", fk=True), _col("CUST_ID", fk=True),
                     _col("BALANCE"), _col("OPEN_DT"), _col("STATUS"), _col("TYPE"), _col("CCY")]},
        {"table_name": "BRANCH", "relevance": "supporting",
         "columns": [_col("BR_CD", pk=True), _col("BR_NAME"), _col("REGION_CD", fk=True)]},
        {"table_name": "CUSTOMER", "relevance": "supporting",
         "columns": [_col("CUST_ID", pk=True), _col("CUST_NAME", pii=True)]},
    ],
    "relationships": [
        _rel("ACCOUNTS", "BR_CD", "BRANCH", "BR_CD"),
        _rel("ACCOUNTS", "CUST_ID", "CUSTOMER", "CUST_ID"),
        # REGION is not a table of the answer — only the far end of a join.
        _rel("BRANCH", "REGION_CD", "REGION", "REGION_CD", source="inferred"),
        # Same-layer join (BRANCH and CUSTOMER are both one hop from ACCOUNTS).
        _rel("CUSTOMER", "CUST_ID", "BRANCH", "BR_CD", kind="unknown"),
    ],
}


def _nodes(lay):
    return {n.id: n for n in lay.nodes}


def test_nothing_to_draw_returns_none():
    assert erd_renderer.layout({"tables": [], "relationships": []}) is None
    assert erd_renderer.render_erd_drawing(None, max_width=500, max_height=500) is None
    assert erd_renderer.render_erd_drawing({"relationships": [{"from_table": "A"}]},
                                           max_width=500, max_height=500) is None


def test_joined_tables_are_at_most_one_layer_apart_and_primary_is_the_root():
    lay = erd_renderer.layout(PAYLOAD)
    nodes = _nodes(lay)
    assert nodes["ACCOUNTS"].layer == 0
    for r in PAYLOAD["relationships"]:
        assert abs(nodes[r["from_table"]].layer - nodes[r["to_table"]].layer) <= 1
    assert nodes["REGION"].kind == "related" and nodes["ACCOUNTS"].kind == "primary"


def test_boxes_in_a_layer_never_overlap():
    lay = erd_renderer.layout(PAYLOAD)
    by_layer: dict[int, list] = {}
    for n in lay.nodes:
        by_layer.setdefault(n.layer, []).append(n)
    for layer in by_layer.values():
        layer.sort(key=lambda n: n.y)
        for a, b in zip(layer, layer[1:]):
            assert a.y + a.height <= b.y


def test_joined_columns_always_shown_and_rest_collapsed():
    nodes = _nodes(erd_renderer.layout(PAYLOAD))
    acc = nodes["ACCOUNTS"]
    shown = [c.name for c in acc.columns]
    assert {"BR_CD", "CUST_ID"} <= set(shown) and len(shown) == erd_renderer.MAX_ROWS
    assert acc.hidden == 8 - erd_renderer.MAX_ROWS
    assert [c.name for c in acc.columns if c.linked] == ["BR_CD", "CUST_ID"]
    # A table the answer did not describe is drawn by its joined column name only.
    assert [c.name for c in nodes["REGION"].columns] == ["REGION_CD"]


def test_each_line_meets_its_columns_row():
    lay = erd_renderer.layout(PAYLOAD)
    nodes = _nodes(lay)
    # Every relationship's two column rows, as (x of the box edge it touches, y).
    row_ys = {erd_renderer._row_y(n, c.name) for n in nodes.values() for c in n.columns if c.linked}
    assert len(lay.edges) == len(PAYLOAD["relationships"])
    for e in lay.edges:
        assert e.start.y in row_ys and e.end.y in row_ys
        # Each end sits exactly on a box's left or right edge.
        edges_x = {n.x for n in nodes.values()} | {n.x + erd_renderer.BOX_WIDTH for n in nodes.values()}
        assert e.start.x in edges_x and e.end.x in edges_x


def test_no_two_lines_share_a_horizontal_segment():
    lay = erd_renderer.layout(PAYLOAD)
    segments = []
    for e in lay.edges:
        pts = e.points
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            if abs(y1 - y2) < 0.01 and abs(x1 - x2) > 0.01:
                segments.append((round(y1, 1), min(x1, x2), max(x1, x2)))
    for i, (y, a1, b1) in enumerate(segments):
        for y2, a2, b2 in segments[i + 1:]:
            if abs(y - y2) < 1:
                assert b1 <= a2 + 0.01 or b2 <= a1 + 0.01, "two lines overlap on one horizontal segment"


def test_inferred_lines_are_dashed_and_cardinality_markers_follow_the_type():
    lay = erd_renderer.layout(PAYLOAD)
    kinds = sorted((e.start.kind, e.end.kind, e.inferred) for e in lay.edges)
    assert ("many", "one", True) in kinds          # BRANCH -> REGION, inferred
    assert ("none", "none", False) in kinds        # unknown cardinality: no marker
    assert kinds.count(("many", "one", False)) == 2


def test_drawing_is_scaled_to_fit_and_never_enlarged():
    small = erd_renderer.render_erd_drawing(PAYLOAD, max_width=200, max_height=900)
    assert isinstance(small, Drawing) and small.width <= 200.01
    big = erd_renderer.render_erd_drawing(PAYLOAD, max_width=10_000, max_height=10_000)
    lay = erd_renderer.layout(PAYLOAD)
    assert abs(big.width - lay.width) < 0.01 and abs(big.height - lay.height) < 0.01


def test_wide_chain_fits_the_page_frame():
    chain = {"tables": [{"table_name": f"T{i}", "relevance": "primary" if i == 0 else "supporting",
                         "columns": [_col("ID", pk=True), _col("NEXT_ID", fk=True)]} for i in range(8)],
             "relationships": [_rel(f"T{i}", "NEXT_ID", f"T{i + 1}", "ID") for i in range(7)]}
    d = erd_renderer.render_erd_drawing(chain, max_width=489.6, max_height=468)
    assert d.width <= 489.61 and d.height <= 468.01


def test_malformed_payload_never_raises():
    weird = {"tables": ["not a dict", {"table_name": None}],
             "relationships": [None, _rel("A", "X", "B", "Y"), {"from_table": "A", "from_column": ""}]}
    d = erd_renderer.render_erd_drawing(weird, max_width=500, max_height=500)
    assert isinstance(d, Drawing)
    assert erd_renderer.edge_count(weird) == 1


def test_report_pdf_contains_the_diagram_for_a_schema_turn():
    turn = {"question": "@schema-exploration how do accounts relate to branches?",
            "narrative": "ACCOUNTS links to BRANCH.", "schema_exploration": PAYLOAD,
            "visualization": None, "columns": [], "rows": [], "row_count": 0}
    with_erd = build_report_pdf(title="t", datasource_name="d", conversation_title="c",
                                generated_at="now", synthesis="s", turns=[turn])
    without = build_report_pdf(title="t", datasource_name="d", conversation_title="c",
                               generated_at="now", synthesis="s",
                               turns=[{**turn, "schema_exploration": {**PAYLOAD, "relationships": []}}])
    assert with_erd.startswith(b"%PDF")
    # The diagram is vector drawing operators plus its legend text.
    assert len(with_erd) > len(without) + 1_000
