"""
schema_exploration/graph.py
────────────────────────────
Relationship expansion over `table_relationships` — pure Python, bounded, and
access-aware. The AGE graph the SQL pipeline uses for join hints is NOT
involved: this needs one SELECT over a plain table, and keeping it in Python
makes every rule here unit-testable without a database.

Rules (all enforced in this module, re-checked by validator.py):

  * Edges come from the SQL pipeline's own authority on joins —
    nl_query/trusted_graph.load_trusted_relationships — loaded ONCE per
    request (never one query per BFS hop). That function keeps a relationship
    only when it was written by an approved method (fk_constraint, manual,
    value_overlap_verified), BOTH join columns are currently visible to the
    caller (a non-stale column_annotations row on a non-stale table, not
    `restricted` without clearance, not a large binary column), and any
    curated `join_condition` names no identifier the caller may not see (it
    is parsed; a hidden column or an unbindable reference rejects the whole
    edge rather than leaking it). A duplicate equality loses to a curated
    transformed condition for the same pair. Sharing it means the join graph
    this mode explains is the join graph the SQL pipeline will actually use.
  * On top of that, an edge is dropped before the walk if EITHER endpoint is
    outside the caller's table grants (checked case-insensitively, like
    every other grant check in this package), or is not a known table in the
    metadata catalog. A restricted table is therefore never a node, never an
    intermediate hop, and never appears in a path "with a gap".
  * `expand()` is a breadth-first walk from the top-N retrieved tables, capped
    by hop depth AND by total visited tables — a hub table in a 1000-table
    core-banking schema can reach hundreds of tables in two hops.
  * `shortest_paths()` finds the shortest join path between every pair of
    seed tables, over accessible tables only.

Edge metadata is preserved for the answer: `source` is derived from
table_relationships.discovery_method (fk_constraint / manual -> a declared
relationship; value_overlap_verified -> inferred from data overlap by the
Knowledge Graph pipeline and approved by a reviewer), `relationship_type` is
the stored cardinality, and `condition` is the curated join_condition when
one exists — for a transformed key (ORBHRM's `PYHDRCDE || PYSOFCDE =
PYDIVCDE`) the naive `A.x = B.y` is not merely incomplete but a join that
matches nothing. There is NO confidence number in table_relationships
(discovery scores live in kg_relationship_candidates and are not copied on
approval), so none is reported.
"""
from __future__ import annotations

import logging
import re
from collections import deque
from dataclasses import dataclass
from typing import Iterable, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.nl_query import trusted_graph
from app.modules.nl_query.schema_exploration.access import AccessScope

logger = logging.getLogger(__name__)

# discovery_method -> contract `source`. NULL predates migration 014, when every
# row was written by the FK sync, so it is a declared constraint too (in
# practice none exist: 014 added the column with DEFAULT 'fk_constraint').
_INFERRED_METHODS = frozenset({"value_overlap_verified"})
_KNOWN_TYPES = frozenset({"one-to-many", "many-to-one", "one-to-one", "many-to-many"})
# A curated join_condition may carry a trailing human NOTE (trusted_graph
# parses only the part before it). The predicate is the "how"; the note is
# a warning worth surfacing on its own.
_NOTE_SPLIT_RE = re.compile(r"(?:^|\n)\s*NOTE\s*:", re.IGNORECASE)


@dataclass(frozen=True)
class Edge:
    from_table:        str
    from_column:       str
    to_table:          str
    to_column:         str
    relationship_type: str          # one-to-many | many-to-one | one-to-one | many-to-many | unknown
    source:            str          # declared | inferred
    discovery_method:  Optional[str]
    join_condition:    Optional[str]
    # Every table the curated condition references (both endpoints plus any
    # third table a transformed rule needs), from trusted_graph. Empty for
    # edges built by hand in tests.
    required_tables:   tuple[str, ...] = ()

    @property
    def predicate(self) -> Optional[str]:
        """The curated join condition without its NOTE, whitespace-normalised; None when not curated."""
        if not (self.join_condition or "").strip():
            return None
        head = _NOTE_SPLIT_RE.split(self.join_condition, maxsplit=1)[0]
        return " ".join(head.split()) or None

    @property
    def note(self) -> Optional[str]:
        """The human NOTE that follows a curated condition, if any."""
        if not self.join_condition:
            return None
        parts = _NOTE_SPLIT_RE.split(self.join_condition, maxsplit=1)
        if len(parts) < 2:
            return None
        return " ".join(parts[1].split()) or None

    @property
    def condition(self) -> str:
        """
        The join condition as a developer would write it: the curated
        predicate when one exists (a transformed or discriminated key), else
        the plain column equality A.x = B.y.
        """
        return self.predicate or f"{self.from_table}.{self.from_column} = {self.to_table}.{self.to_column}"

    @property
    def key(self) -> tuple[str, str, str, str]:
        """Case-folded identity, so duplicate rows collapse."""
        return (
            self.from_table.upper(), self.from_column.upper(),
            self.to_table.upper(), self.to_column.upper(),
        )


def source_of(discovery_method: Optional[str]) -> str:
    return "inferred" if (discovery_method or "") in _INFERRED_METHODS else "declared"


def _edge_from_row(row) -> Edge:
    rel_type = (row.get("relationship_type") or "").strip()
    return Edge(
        from_table=row["from_table"],
        from_column=row["from_column"],
        to_table=row["to_table"],
        to_column=row["to_column"],
        relationship_type=rel_type if rel_type in _KNOWN_TYPES else "unknown",
        source=source_of(row.get("discovery_method")),
        discovery_method=row.get("discovery_method"),
        join_condition=row.get("join_condition"),
        required_tables=tuple(row.get("required_tables") or ()),
    )


async def load_edges(
    *,
    datasource_id: str,
    schema_name: str,
    tenant_id: str,
    scope: AccessScope,
    known_tables: Iterable[str],
    db: AsyncSession,
) -> list[Edge]:
    """
    Every relationship of the schema the caller may traverse.

    Two queries, both through trusted_graph: the caller's current column
    visibility, then the approved relationships whose join columns (and any
    curated condition) are all inside it. See the module docstring.

    `known_tables` is the catalog of non-stale, GRANTED tables that have
    metadata, in stored casing (context_builder.list_known_tables applies the
    case-insensitive grant check). It doubles as the exact-case grant list
    trusted_graph's SQL filters on — so the grant is still applied INSIDE the
    SQL, and the case-insensitive comparison has already happened. An edge to
    a table with no metadata at all is dropped: the answer could name it but
    never describe it, and "every table in the answer exists in the retrieved
    metadata" is a hard rule. filter_edges() then re-checks both rules in
    Python, which is what the unit tests exercise without a database.

    A failure here (e.g. a database without the relationship columns this
    reads) yields NO edges rather than a failed turn: the answer loses its
    joins, not its tables. It runs in a savepoint so the session survives.
    """
    known = [t for t in dict.fromkeys(known_tables) if t]
    # Admins (no grant list) are unrestricted; everyone else is held to the
    # known, granted catalog.
    allowed = None if scope.allowed_upper is None else set(known)
    try:
        async with db.begin_nested():
            visibility = await trusted_graph.load_column_visibility(
                datasource_id, schema_name, tenant_id, db,
                allowed_tables=allowed, clearance=scope.clearance,
            )
            rows = await trusted_graph.load_trusted_relationships(
                datasource_id, schema_name, tenant_id, db,
                allowed_tables=allowed, clearance=scope.clearance, visibility=visibility,
            )
    except Exception as exc:
        logger.warning("Schema exploration: relationships unavailable (%s) — answering without joins.",
                       type(exc).__name__)
        return []
    known_upper = {t.upper() for t in known}
    return filter_edges((_edge_from_row(r) for r in rows), scope=scope, known_upper=known_upper)


def filter_edges(edges: Iterable[Edge], *, scope: AccessScope, known_upper: set[str]) -> list[Edge]:
    """
    Keep an edge only when both endpoints are permitted AND known. Pure, so
    the access rule is testable on in-memory edges; load_edges() applies it
    to what the SQL returned.
    """
    kept: dict[tuple[str, str, str, str], Edge] = {}
    for e in edges:
        if not (scope.table_allowed(e.from_table) and scope.table_allowed(e.to_table)):
            continue
        if e.from_table.upper() not in known_upper or e.to_table.upper() not in known_upper:
            continue
        kept.setdefault(e.key, e)   # first occurrence wins; duplicates collapse
    return list(kept.values())


def build_adjacency(edges: Iterable[Edge]) -> dict[str, list[tuple[str, Edge]]]:
    """Undirected adjacency keyed by UPPER table name (joins work both ways)."""
    adj: dict[str, list[tuple[str, Edge]]] = {}
    for e in edges:
        a, b = e.from_table.upper(), e.to_table.upper()
        adj.setdefault(a, []).append((b, e))
        adj.setdefault(b, []).append((a, e))
    return adj


@dataclass
class Expansion:
    tables: list[str]       # UPPER names reached, seeds first, then by hop distance
    edges:  list[Edge]      # every edge with both endpoints inside `tables`
    depth:  dict[str, int]  # UPPER name -> hop distance from the nearest seed
    truncated: bool         # the node cap stopped the walk


def expand(
    seeds: Iterable[str],
    edges: Iterable[Edge],
    *,
    max_depth: int,
    max_nodes: int,
) -> Expansion:
    """
    Bounded breadth-first expansion from `seeds` over `edges`.

    Seeds are visited first (depth 0) so they can never be evicted by the
    node cap; after that the walk proceeds by hop distance, so when the cap
    bites it is the FARTHEST tables that are left out. Cycles are harmless
    (`depth` doubles as the visited set). Tables that are disconnected from
    every seed are simply never reached.
    """
    edges = list(edges)
    adj = build_adjacency(edges)
    depth: dict[str, int] = {}
    order: list[str] = []
    queue: deque[str] = deque()
    truncated = False

    for s in seeds:
        key = (s or "").upper()
        if key and key not in depth and len(order) < max_nodes:
            depth[key] = 0
            order.append(key)
            queue.append(key)

    while queue:
        node = queue.popleft()
        d = depth[node]
        if d >= max_depth:
            continue
        for neighbour, _edge in adj.get(node, ()):
            if neighbour in depth:
                continue
            if len(order) >= max_nodes:
                truncated = True
                break
            depth[neighbour] = d + 1
            order.append(neighbour)
            queue.append(neighbour)
        if truncated:
            break

    inside = set(order)
    kept = [e for e in edges if e.from_table.upper() in inside and e.to_table.upper() in inside]
    return Expansion(tables=order, edges=kept, depth=depth, truncated=truncated)


def shortest_path(start: str, goal: str, adj: dict[str, list[tuple[str, Edge]]], *, max_hops: int) -> Optional[list[str]]:
    """Shortest path (list of UPPER table names) between two tables, or None."""
    start, goal = start.upper(), goal.upper()
    if start == goal:
        return [start]
    prev: dict[str, Optional[str]] = {start: None}
    queue: deque[tuple[str, int]] = deque([(start, 0)])
    while queue:
        node, hops = queue.popleft()
        if hops >= max_hops:
            continue
        for neighbour, _edge in adj.get(node, ()):
            if neighbour in prev:
                continue
            prev[neighbour] = node
            if neighbour == goal:
                path = [goal]
                cur: Optional[str] = node
                while cur is not None:
                    path.append(cur)
                    cur = prev[cur]
                return list(reversed(path))
            queue.append((neighbour, hops + 1))
    return None


def shortest_paths(seeds: Iterable[str], edges: Iterable[Edge], *, max_hops: int) -> list[list[str]]:
    """
    Shortest join path for every pair of seed tables that is connected within
    `max_hops`, over the (already access-filtered) edges. Because the edges
    were filtered BEFORE the walk, a path can never pass through a table the
    caller may not see — such a pair simply reports no path.
    """
    adj = build_adjacency(edges)
    uniq = list(dict.fromkeys((s or "").upper() for s in seeds if s))
    paths: list[list[str]] = []
    for i, a in enumerate(uniq):
        for b in uniq[i + 1:]:
            p = shortest_path(a, b, adj, max_hops=max_hops)
            if p and len(p) > 1:
                paths.append(p)
    return paths


@dataclass(frozen=True)
class Join:
    """
    One way to join a pair of tables: a single relationship, or every column
    pair of one composite key (which is one join, stored as several rows).
    """
    edges: tuple[Edge, ...]

    @property
    def condition(self) -> str:
        return " AND ".join(e.condition for e in self.edges)


def _is_composite_key(plain: list[tuple[Edge, str, str]]) -> bool:
    """
    Whether a table pair's plain equalities are the column pairs of ONE key.

    table_relationships stores no constraint name, so this is structural: each
    side's columns must all differ. Two columns pointing at the SAME target
    column (PYEMPMAS.PYCATCDE and .PYDIVCDE -> PYCODMAS.code) are therefore
    genuinely different relationships, and AND-ing them would match nothing.
    A value-overlap edge was approved on its own evidence, one column pair at a
    time, so it is never treated as part of a key.
    """
    if len(plain) < 2:
        return False
    if any(e.discovery_method in _INFERRED_METHODS for e, _, _ in plain):
        return False
    return (len({near for _, near, _ in plain}) == len(plain)
            and len({far for _, _, far in plain}) == len(plain))


def joins_between(table_a: str, table_b: str, edges: Iterable[Edge]) -> list[Join]:
    """
    Every distinct way to join two tables, in edge order. A curated condition
    is a complete join on its own; plain equalities either form one composite
    key or are alternatives the caller must choose between by meaning.
    """
    a, b = table_a.upper(), table_b.upper()
    pair: list[tuple[Edge, str, str]] = []
    seen: set[tuple[str, str]] = set()
    for e in edges:
        ends = (e.from_table.upper(), e.to_table.upper())
        if ends == (a, b):
            near, far = e.from_column.upper(), e.to_column.upper()
        elif ends == (b, a):
            near, far = e.to_column.upper(), e.from_column.upper()
        else:
            continue
        if e.predicate is None:
            # The same column pair written in both directions is one relationship.
            if (near, far) in seen:
                continue
            seen.add((near, far))
        pair.append((e, near, far))

    plain = [item for item in pair if item[0].predicate is None]
    composite = _is_composite_key(plain)
    joins: list[Join] = []
    for e, _, _ in pair:
        if e.predicate is not None or not composite:
            joins.append(Join((e,)))
        elif e is plain[0][0]:
            joins.append(Join(tuple(item[0] for item in plain)))
    return joins


def hops_along(path: list[str], edges: Iterable[Edge]) -> list[list[Join]]:
    """
    The ways to make each hop of `path`, one list per hop. A hop with no known
    join is omitted, so `len(result) != len(path) - 1` means the path is broken.
    """
    edges = list(edges)
    hops = (joins_between(a, b, edges) for a, b in zip(path, path[1:]))
    return [joins for joins in hops if joins]
