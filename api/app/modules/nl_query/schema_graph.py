"""
api/app/modules/nl_query/schema_graph.py
─────────────────────────────────────────
Apache AGE property-graph integration for multi-hop join path discovery.

WHY APACHE AGE?
  Finding the shortest join path between two tables requires traversing a
  graph: each table is a node, each FK relationship is an edge.  For simple
  one-hop cases a SQL join on table_relationships suffices.  For multi-hop
  (orders → order_lines → products → categories) a graph traversal is cleaner
  and more general than recursive CTEs.

WHY NOT ALWAYS USE AGE?
  AGE requires:
    1.  The `age` extension installed in PostgreSQL
    2.  `LOAD 'age'` executed at session start (every connection)
    3.  psycopg2 (not asyncpg) — AGE returns `agtype` which asyncpg can't
        deserialise natively
  If any of these fail we fall back gracefully to a direct query on
  `table_relationships` which already holds the same data.

INTEGRATION:
  This module is called by context_builder.py.  The caller wraps the
  synchronous functions with asyncio.get_event_loop().run_in_executor()
  so they don't block the FastAPI event loop.

GRAPH SCHEMA:
  Nodes:  (:Table {name, schema_name, datasource_id, tenant_id})
  Edges:  [:JOINS_ON {from_column, to_column, relationship_type, is_discovered}]

CYPHER QUERIES (Apache AGE Cypher subset):
  MERGE is used for upserts — idempotent, safe to call repeatedly.
  shortestPath is used for join path lookup.
"""

import json
import logging
import re
import uuid
from typing import Optional

logger = logging.getLogger(__name__)

# ── AGE graph name (must match the one in the migration) ───────────────────
GRAPH_NAME = "insightx_schema_graph"
_SAFE_IDENT = re.compile(r'^[a-zA-Z_][a-zA-Z0-9_$.]*$')

# Row cap on the per-pair path query. A named constant because the guard in
# `_shortest_path_rows` compares against it — if the two drift apart the guard
# silently stops firing, which is the failure mode it exists to prevent.
_PATH_ROW_LIMIT = 20


def _safe(name: str) -> str:
    if not _SAFE_IDENT.match(name):
        raise ValueError(f"Unsafe identifier for AGE query: {name!r}")
    return name


# ──────────────────────────────────────────────────────────────────────────────
# Connection factory
# ──────────────────────────────────────────────────────────────────────────────

def _make_age_conn(database_url: str):
    import psycopg2
    import psycopg2.extras

    # Convert SQLAlchemy async URL to plain psycopg2 DSN.
    dsn = database_url.replace("postgresql+asyncpg://", "postgresql://")

    conn = psycopg2.connect(dsn, cursor_factory=psycopg2.extras.RealDictCursor)
    conn.autocommit = False

    with conn.cursor() as cur:
        try:
            # FIX: non-superuser roles (insightx_app) can only LOAD a library
            # whose literal string argument begins with "$libdir/plugins/" —
            # PostgreSQL checks this string directly, regardless of where the
            # bare name 'age' would otherwise resolve on disk. A symlink at
            # $libdir/plugins/age.so alone is not enough; the LOAD call itself
            # must reference that path explicitly, or a superuser-only
            # RuntimeError like "access to library age is not allowed" results.
            # Reference: https://www.postgresql.org/docs/current/sql-load.html
            cur.execute("LOAD '$libdir/plugins/age';")
            cur.execute("SET search_path = ag_catalog, \"$user\", public;")
        except Exception as e:
            conn.close()
            raise RuntimeError(f"AGE not available on this PostgreSQL instance: {e}") from e
    return conn


def build_schema_graph_sync(
    database_url:  str,
    relationships: list[dict],
    datasource_id: str,
    tenant_id:     str,
) -> dict:
    conn = _make_age_conn(database_url)
    nodes = 0
    edges = 0
    skipped = 0

    try:
        with conn.cursor() as cur:
            for rel in relationships:
                try:
                    schema, from_tbl, to_tbl, from_col, to_col = (
                        _safe(rel.get(key)) for key in (
                            "schema_name", "from_table", "to_table", "from_column", "to_column"))
                except (ValueError, TypeError):
                    # This is a derived, optional projection of annotations.
                    # One malformed imported identifier must not roll back all
                    # otherwise valid join paths. Never repair or interpolate
                    # it: exclude that edge, preserve the source for review,
                    # and surface how many relationships were skipped.
                    skipped += 1
                    logger.warning("AGE relationship skipped: invalid table/column identifier (%r -> %r).",
                                   rel.get("from_table"), rel.get("to_table"))
                    continue
                rel_type  = rel.get("relationship_type", "many-to-one")
                ds_id     = str(datasource_id)
                t_id      = str(tenant_id)

                # Upsert FROM node
                cur.execute(_cypher(f"""
                    MERGE (t:Table {{
                        name:          '{from_tbl}',
                        schema_name:   '{schema}',
                        datasource_id: '{ds_id}',
                        tenant_id:     '{t_id}'
                    }})
                    RETURN t
                """))
                nodes += 1

                # Upsert TO node
                cur.execute(_cypher(f"""
                    MERGE (t:Table {{
                        name:          '{to_tbl}',
                        schema_name:   '{schema}',
                        datasource_id: '{ds_id}',
                        tenant_id:     '{t_id}'
                    }})
                    RETURN t
                """))
                nodes += 1

                # Upsert edge (directed: from_table → to_table)
                #
                # The MATCH must repeat ALL FOUR properties the vertex MERGE
                # above keys on. It used to constrain only `name` and
                # `datasource_id`, while vertices are identified by
                # (name, schema_name, datasource_id, tenant_id) — so `a` and `b`
                # each bound to EVERY vertex sharing a name within the
                # datasource, across schemas and tenants. MERGE then ran over
                # the cartesian product of those bindings, creating an edge per
                # pair: one relationship row could produce n×m edges, some of
                # them joining tables in different schemas or belonging to a
                # different tenant, which would then be fed to the SQL
                # generator as join hints.
                #
                # Not yet observed in production (audited: 0 cross-schema and 0
                # cross-tenant edges), because no datasource here has the same
                # table name in two schemas. It needs exactly one to fire.
                # Narrowing the MATCH can only ever bind FEWER vertices, never
                # more, so this cannot lose a legitimate edge.
                cur.execute(_cypher(f"""
                    MATCH (a:Table {{
                              name:          '{from_tbl}',
                              schema_name:   '{schema}',
                              datasource_id: '{ds_id}',
                              tenant_id:     '{t_id}'
                          }}),
                          (b:Table {{
                              name:          '{to_tbl}',
                              schema_name:   '{schema}',
                              datasource_id: '{ds_id}',
                              tenant_id:     '{t_id}'
                          }})
                    MERGE (a)-[e:JOINS_ON {{
                        from_column:       '{from_col}',
                        to_column:         '{to_col}',
                        relationship_type: '{rel_type}'
                    }}]->(b)
                    RETURN e
                """))
                edges += 1

        conn.commit()
        logger.info("AGE graph built: %d node upserts, %d edge upserts.", nodes, edges)
        return {"nodes": nodes, "edges": edges, "skipped_relationships": skipped}

    except Exception as e:
        conn.rollback()
        raise
    finally:
        conn.close()


def purge_schema_graph_sync(
    database_url:  str,
    datasource_id: str,
    tenant_id:     str,
    schema_name:   str,
) -> dict:
    """
    Delete every Table vertex (and, via DETACH, every JOINS_ON edge touching
    it) for one datasource+tenant+schema.

    WHY THIS IS NEEDED
      build_schema_graph_sync above is MERGE-only — it upserts vertices and
      edges and never removes anything. That is correct for a normal reindex,
      where the schema is the same and re-running should be idempotent. It is
      WRONG after a datasource is repointed at a different database: the old
      database's join edges would survive forever, and find_join_paths_sync
      filters only on datasource_id, so the SQL generator would keep being
      handed join hints for foreign keys that no longer exist. Rebuilding
      cannot fix that on its own, because a MERGE never deletes.

      Called from datasources.service._purge_stale_graphs on a connection
      update, before the background reindex re-MERGEs the new schema's edges.

    Safe to call when the graph holds nothing for that key — DETACH DELETE on
    an empty match is a no-op, so this doubles as "ensure clean".
    """
    conn = _make_age_conn(database_url)

    try:
        with conn.cursor() as cur:
            cur.execute(_cypher(f"""
                MATCH (t:Table {{
                    schema_name:   '{_safe(schema_name)}',
                    datasource_id: '{str(datasource_id)}',
                    tenant_id:     '{str(tenant_id)}'
                }})
                DETACH DELETE t
            """))

        conn.commit()
        logger.info(
            "AGE graph purged for datasource=%s schema=%s.",
            datasource_id, schema_name,
        )
        return {"purged": True}

    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _scope_literal(value: str) -> str:
    """Escape a Cypher string without allowing the SQL dollar delimiter out."""
    return str(value).replace("\\", "\\\\").replace("'", "\\'").replace("$", "\\u0024")


def _path_query(ds_id: str, t1: str, t2: str, max_hops: int, *,
                tenant_id: Optional[str] = None, schema_name: Optional[str] = None) -> str:
    """
    All paths of 1..max_hops hops between two tables of one datasource.

    CASE-INSENSITIVE MATCH (deliberate): vertex identity is keyed on a plain
    string `name`, and this codebase has more than one source of table-name
    casing feeding into it — table_relationships (FK sync / manual / Knowledge
    Graph approve) vs table_annotations/m3_table_embeddings (what
    select_relevant_tables hands to this function). Those can legitimately
    disagree (confirmed after an annotation restore-from-backup left the two
    sources on different casing conventions for the same tables), and an
    exact-string MATCH then finds zero edges even though the graph has them.
    toLower() on both sides in a WHERE clause (not inline node properties)
    makes the match robust to that without touching how vertices are written —
    write-side casing is left exactly as-is.
    """
    scoped = ""
    for field, value in (("tenant_id", tenant_id), ("schema_name", schema_name)):
        if value is not None:
            literal = _scope_literal(value)
            scoped += f"\n          AND a.{field} = '{literal}' AND b.{field} = '{literal}'"
    return f"""
        MATCH p = (a:Table {{datasource_id: '{_scope_literal(ds_id)}'}})
                  -[:JOINS_ON*1..{max_hops}]-
                  (b:Table {{datasource_id: '{_scope_literal(ds_id)}'}})
        WHERE toLower(a.name) = toLower('{_scope_literal(t1)}')
          AND toLower(b.name) = toLower('{_scope_literal(t2)}'){scoped}
        RETURN nodes(p), relationships(p)
        LIMIT {_PATH_ROW_LIMIT}
    """


def _shortest_path_rows(cur, ds_id: str, t1: str, t2: str, max_hops: int, *,
                        tenant_id: Optional[str] = None, schema_name: Optional[str] = None) -> list:
    """
    Rows for one table pair, guaranteed to contain the genuinely shortest path.

    DEFENCE IN DEPTH, NOT A BUG FIX — read this before deciding it is dead code.

    `_PATH_ROW_LIMIT` stops a densely connected schema returning a
    combinatorial number of paths, and the query cannot `ORDER BY` (ordering on
    a path variable is AGE issue #1045). In principle that means the rows are
    an arbitrary subset once the limit binds, and the caller's `min()` over
    them could miss a genuinely shorter path — a 1-hop edge crowded out by
    twenty 3-hop ones, silently turning a direct join into a three-table
    detour.

    MEASURED, that does not happen: AGE's variable-length expansion is
    breadth-first, so it emits paths in ASCENDING hop order. On a fixture with
    32 paths (one 1-hop, thirty 2-hop, one 3-hop) the twenty returned rows were
    `[1, 2, 2, ... 2]` — sorted, with the 1-hop first and the 3-hop truncated
    away. The shortest is therefore always among the first rows returned, and
    the theoretical failure above cannot occur today.

    This is kept anyway because that ordering is an undocumented implementation
    detail of AGE's VLE, not a guarantee, and the failure it would cause is
    silent — this module's history is a series of exactly that kind of silent
    AGE failure. It costs nothing until it is needed: the guard only fires when
    the limit is exactly reached (measured at 0 of 100 connected pairs on the
    live graph), and re-resolves by raising the hop bound from 1, where the
    first bound that matches anything is exact by construction and needs no
    ordering. `test_age_graph_integrity.py` pins the ordering assumption, so if
    a future AGE version changes it the guard is already here.

    Deliberately NOT escalating unconditionally, even though that is simpler
    and also exact: measured over a real 12-table selection (66 pairs) it runs
    ~1.5x slower, because most pairs have no path at all and each one then pays
    three queries instead of one.
    """
    scope = {"tenant_id": tenant_id, "schema_name": schema_name}
    cur.execute(_cypher(_path_query(ds_id, t1, t2, max_hops, **scope),
                        "path_nodes agtype, path_rels agtype"))
    rows = cur.fetchall()

    if len(rows) < _PATH_ROW_LIMIT:
        return rows

    logger.info(
        "AGE path query for %s <-> %s hit the %d-row limit — re-resolving by "
        "hop bound so the shortest path cannot be truncated away.",
        t1, t2, _PATH_ROW_LIMIT,
    )
    for hops in range(1, max_hops + 1):
        cur.execute(_cypher(_path_query(ds_id, t1, t2, hops, **scope),
                            "path_nodes agtype, path_rels agtype"))
        narrowed = cur.fetchall()
        if narrowed:
            return narrowed
    return rows


def find_join_paths_sync(
    database_url:  str,
    datasource_id: str,
    table_names:   list[str],
    max_hops:      int = 3,
    *,
    tenant_id:     Optional[str] = None,
    schema_name:   Optional[str] = None,
) -> list[dict]:
    """
    Find join paths between every pair of selected tables using Apache AGE.

    FIX (this version): no longer uses Cypher's shortestPath() function.
    shortestPath() has a confirmed, open upstream bug in Apache AGE
    (https://github.com/apache/age/issues/2162 — "Neo4j is able to find the
    shortest path between nodes, but AGE fails to do so") where it can
    return no path even when a direct, single-hop edge demonstrably exists
    between the two endpoint vertices. This was silently causing every
    join-path lookup to fall back to the flat SQL table, even for pairs
    with a real, provable 1-hop connection (confirmed by cross-referencing
    production logs against the graph's own vertex/edge dump — e.g.
    account<->applicant and applicant<->risk_grading both have real edges,
    yet shortestPath() reported no path for either, every time).

    The AGE project itself has acknowledged this class of problem: it has
    been building a dedicated replacement BFS engine (age_shortest_path,
    merged into the codebase mid-2026) specifically because the old Cypher
    shortestPath() function is unreliable.

    Instead, this now uses a plain variable-length MATCH — AGE's most
    basic, most heavily-tested Cypher construct, not a specialised
    path-finding function — to retrieve ALL paths up to max_hops between
    the two vertices, then picks the shortest one in Python by comparing
    edge counts. This also avoids ORDER BY / WHERE on a path variable,
    which is a SEPARATE, independently-confirmed AGE limitation
    (https://github.com/apache/age/issues/1045 — "could not find rte for p").
    Both of the constructs this fix avoids are specialised path-variable
    operations; plain MATCH + RETURN is not.

    _PATH_ROW_LIMIT bounds the result set defensively against combinatorial
    blowup in densely-connected schemas. It does NOT endanger the shortest-path
    choice: AGE expands variable-length matches breadth-first and so emits
    paths in ascending hop order (measured — see `_shortest_path_rows`), and on
    the live graph 0 of 100 connected pairs even reach the limit.
    `_shortest_path_rows` keeps a guard for the case where a future AGE version
    stops ordering that way, since the resulting wrong join hint would be
    silent.
    """
    conn = _make_age_conn(database_url)
    paths: list[dict] = []
    seen_pairs: set[tuple] = set()
    ds_id = str(datasource_id)
    # Set when a pair query raises. See the handler below for why this aborts
    # the whole call instead of continuing to the next pair.
    graph_error: Optional[Exception] = None

    try:
        with conn.cursor() as cur:
            for i, t1 in enumerate(table_names):
                if graph_error is not None:
                    break
                for t2 in table_names[i + 1:]:
                    if graph_error is not None:
                        break
                    pair = tuple(sorted([t1, t2]))
                    if pair in seen_pairs:
                        continue
                    seen_pairs.add(pair)

                    try:
                        _t1 = _safe(t1)
                        _t2 = _safe(t2)
                    except ValueError:
                        logger.warning("Skipping unsafe table name in AGE query: %s / %s", t1, t2)
                        continue

                    # FIX: plain MATCH instead of shortestPath(). Returns
                    # every path up to max_hops; the shortest is selected
                    # in Python below rather than relying on AGE's
                    # (confirmed buggy) built-in shortest-path algorithm.
                    # See _path_query for the case-insensitivity rationale and
                    # _shortest_path_rows for the row-limit guard.
                    try:
                        rows = _shortest_path_rows(cur, ds_id, _t1, _t2, max_hops,
                            tenant_id=tenant_id, schema_name=schema_name)
                        if tenant_id is not None or schema_name is not None:
                            # AGE VLE endpoints are scoped by the query; vet
                            # EVERY intermediate vertex before choosing a path.
                            # The relational BFS caller supplies completeness
                            # when stale AGE vertices crowd a capped row set.
                            rows = [r for r in rows if _path_nodes_in_scope(
                                r.get("path_nodes") or r.get(0, ""), ds_id,
                                tenant_id=tenant_id, schema_name=schema_name)]
                        if rows:
                            # Pick the row with the fewest edges (shortest
                            # path) — this is the job shortestPath() would
                            # normally do, done here in Python instead
                            # since the built-in function can't be trusted.
                            best_row = min(
                                rows,
                                key=lambda r: _count_path_edges(
                                    r.get("path_rels") or r.get(1, "")
                                ),
                            )
                            nodes_str = best_row.get("path_nodes") or best_row.get(0, "")
                            rels_str  = best_row.get("path_rels")  or best_row.get(1, "")
                            edges = _parse_agtype_relationships(nodes_str, rels_str)
                            paths.extend(edges)
                    except Exception as e:
                        # AN EXCEPTION HERE IS NEVER "no path between these two
                        # tables". A pair with no connecting path returns ZERO
                        # ROWS — `rows` is empty and the `if rows:` above simply
                        # does nothing. Reaching this handler means the QUERY
                        # ITSELF failed, which is always a real problem with the
                        # graph or the session.
                        #
                        # This used to log "No AGE path between X and Y" at
                        # DEBUG — a message asserting the opposite of what had
                        # happened, at a level nobody sees. That is precisely
                        # how a corrupted graph went unnoticed for weeks while
                        # every single join-path lookup silently returned
                        # nothing and fell back to flat SQL.
                        #
                        # Abort the whole call rather than continue: these
                        # failures are properties of the GRAPH, not of the pair
                        # (the classic one, 'insert_vertex_entry: failed due to
                        # duplicate', fires whenever the label being walked
                        # holds two rows with the same graphid, so it hits every
                        # pair identically). Continuing would issue N more
                        # doomed queries, each costing a rollback + a re-LOAD +
                        # a commit — 66 pairs of pure waste for 12 tables — and
                        # would bury the real cause under identical log lines.
                        graph_error = e
                        conn.rollback()   # reset after the failed query
                        # Re-load AGE after rollback (must use the identical
                        # plugins-path LOAD form or the session-reset itself
                        # fails for non-superuser roles).
                        with conn.cursor() as reset_cur:
                            reset_cur.execute("LOAD '$libdir/plugins/age';")
                            reset_cur.execute("SET search_path = ag_catalog, \"$user\", public;")
                        conn.commit()

        conn.commit()

        if graph_error is not None:
            logger.error(
                "Apache AGE join-path lookup FAILED and returned no paths for "
                "datasource=%s (first failing pair aborted the run): %s\n"
                "The SQL generator will fall back to direct table_relationships "
                "rows only, so MULTI-HOP joins are unavailable until this is "
                "fixed. If the message mentions 'insert_vertex_entry: failed "
                "due to duplicate', the graph holds rows sharing a graphid — "
                "check with: SELECT count(*), count(DISTINCT id) FROM "
                "insightx_schema_graph.\"Table\"; migration "
                "0013_repair_age_join_graph repairs it and installs a unique "
                "index so it cannot recur.",
                ds_id, graph_error,
            )
            return []
        # B1 — collapse the all-pairs union's duplicates before returning.
        # Done here (not at the caller) so EVERY consumer of this function gets
        # a deduplicated edge list, including the /index path and any future
        # caller, rather than each having to remember to dedup.
        deduped = dedup_edges(paths)
        if len(deduped) != len(paths):
            logger.info(
                "AGE join paths deduplicated: %d edge(s) -> %d unique for tables %s.",
                len(paths), len(deduped), table_names,
            )
        return deduped
    finally:
        conn.close()


def _path_nodes_in_scope(nodes_agtype, datasource_id, *, tenant_id=None, schema_name=None):
    """Reject an AGE path if even one intermediate node belongs elsewhere."""
    objects = _split_top_level_objects(nodes_agtype or "")
    if not objects:
        return False
    for node in objects:
        properties = _extract_properties(node)
        if str(properties.get("datasource_id", "")) != str(datasource_id):
            return False
        if tenant_id is not None and properties.get("tenant_id") != tenant_id:
            return False
        if schema_name is not None and properties.get("schema_name") != schema_name:
            return False
    return True


def edge_key(edge: dict) -> tuple:
    """
    Canonical identity of a join edge, used to deduplicate (B1).

    A join condition is SYMMETRIC: `a.x = b.y` and `b.y = a.x` are the same
    edge. The two endpoints are therefore sorted, so a path that happens to
    traverse an edge in the opposite direction cannot produce a second copy.

    Keyed on (table, COLUMN) pairs rather than table names alone, so two
    genuinely different foreign keys between the same pair of tables — e.g.
    account.createdBy -> user.id AND account.approvedBy -> user.id — remain
    two distinct edges. Collapsing those would silently delete a real join
    path, which is the opposite of the bug being fixed.
    """
    a = (edge.get("from_table", ""), edge.get("from_column", ""))
    b = (edge.get("to_table", ""),   edge.get("to_column", ""))
    return tuple(sorted([a, b]))


def dedup_edges(edges: list[dict]) -> list[dict]:
    """
    Remove duplicate join edges, preserving first-seen order.

    WHY THIS IS NEEDED (B1)
    ───────────────────────
    find_join_paths_sync() walks every PAIR of selected tables and unions the
    edges of each pair's shortest path. For tables A-B-C that means:
        (A,B) -> A·B          (A,C) -> A·B, B·C          (B,C) -> B·C
    i.e. A·B and B·C are each emitted twice. With 12 selected tables the
    baseline logs show 36-54 edges where a spanning tree needs 11 — the same
    join condition repeated up to 5x in the prompt, crowding out real context
    and inviting the model to over-join.
    """
    seen: set[tuple] = set()
    out: list[dict] = []
    for e in edges:
        k = edge_key(e)
        if k not in seen:
            seen.add(k)
            out.append(e)
    return out


def _count_path_edges(rels_agtype: str) -> int:
    """
    Count how many edge objects are present in a relationships(p) agtype
    string. Used to pick the shortest of several returned paths in Python —
    the role shortestPath() would normally play, done manually here since
    that function can't be relied on (see find_join_paths_sync docstring).
    """
    if not rels_agtype:
        return 0
    return len(_split_top_level_objects(rels_agtype))


def _cypher(query: str, columns: str = "result agtype") -> str:
    return (
        f"SELECT * FROM ag_catalog.cypher("
        f"    '{GRAPH_NAME}',"
        f"    $cypher${query}$cypher$"
        f") AS ({columns});"
    )


# ──────────────────────────────────────────────────────────────────────────────
# agtype parsing helpers
# ──────────────────────────────────────────────────────────────────────────────
#
# Apache AGE serialises vertices and edges to text as JSON-like objects with
# a trailing type suffix, e.g.:
#
#   vertex:  {"id": 844424930131969, "label": "Table",
#             "properties": {"name": "account", ...}}::vertex
#
#   edge:    {"id": 1125899906842625, "label": "JOINS_ON",
#             "start_id": 844424930131969, "end_id": 844424930131970,
#             "properties": {"from_column": "branchId", ...}}::edge
#
# nodes(path) and relationships(path) each return a LIST of these objects as
# a single agtype string, e.g. "[{...}, {...}]".
#
# start_id/end_id on an edge always refer to the vertices as they were
# CREATED by MERGE (a)-[e]->(b) in build_schema_graph_sync — i.e. start_id
# is always the "from" table's vertex id and end_id is always the "to"
# table's vertex id, regardless of which direction shortestPath traversed
# the edge during the undirected match "-[:JOINS_ON*1..N]-".  This means we
# can trust start_id → from_table and end_id → to_table directly, with no
# need to reason about path traversal order.
# ──────────────────────────────────────────────────────────────────────────────

def _split_top_level_objects(s: str) -> list[str]:
    """
    Split a `[{...}, {...}, ...]`-style agtype array string into individual
    object substrings, using a balanced-brace scan (not a regex) so that
    nested objects — e.g. the "properties": {...} dict inside each
    vertex/edge object — do not prematurely terminate the split.

    Returns each top-level `{...}` object as a full substring, e.g.
    '{"id": 1, "label": "Table", "properties": {"name": "account"}}'.
    """
    objects: list[str] = []
    depth = 0
    start: Optional[int] = None
    for i, ch in enumerate(s):
        if ch == '{':
            if depth == 0:
                start = i
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0 and start is not None:
                objects.append(s[start:i + 1])
                start = None
    return objects


def _extract_int_field(obj_str: str, field: str) -> Optional[str]:
    """Extract a numeric field (id, start_id, end_id) as a raw digit string."""
    m = re.search(rf'"{field}"\s*:\s*(\d+)', obj_str)
    return m.group(1) if m else None


def _extract_properties(obj_str: str) -> dict:
    """
    Extract and parse the "properties": {...} dict from a vertex/edge object.

    AGE sometimes annotates property values with a type suffix (e.g.
    "value"::text) — these are stripped before JSON parsing, same as the
    original single-column parser did.
    """
    m = re.search(r'"properties"\s*:\s*(\{[^{}]*\})', obj_str, re.DOTALL)
    if not m:
        return {}
    props_str = re.sub(r'::\w+', '', m.group(1))
    try:
        return json.loads(props_str)
    except json.JSONDecodeError as e:
        logger.debug("AGE properties parse warning: %s", e)
        return {}


def _parse_vertex_names(nodes_agtype: str) -> dict[str, str]:
    """
    Parse nodes(path) agtype text into a {vertex_id: table_name} map.

    Returns an empty dict (not an exception) if nodes_agtype is empty or
    unparseable — callers degrade gracefully to an edge list with no
    from_table/to_table rather than raising.
    """
    id_to_name: dict[str, str] = {}
    for obj in _split_top_level_objects(nodes_agtype or ""):
        vid = _extract_int_field(obj, "id")
        if not vid:
            continue
        props = _extract_properties(obj)
        name = props.get("name")
        if name:
            id_to_name[vid] = name
    return id_to_name


def _parse_agtype_relationships(nodes_agtype: str, rels_agtype: str) -> list[dict]:
    """
    Combine nodes(path) and relationships(path) agtype text into a list of
    fully-resolved join edges.

    FIX (previously): only rels_agtype was available, so from_table/to_table
    were never populated — this function returned edges with only
    from_column/to_column, which rendered as a broken join hint in the
    prompt (e.g. "schema..col = schema..col").

    Now: each edge's start_id/end_id are resolved against the vertex-id → name
    map built from nodes_agtype, giving correctly populated from_table/to_table.

    Returns a list of dicts:
        {"from_table": ..., "from_column": ..., "to_table": ..., "to_column": ...,
         "relationship_type": ...}

    An edge is only included if all four of from_table/from_column/to_table/
    to_column resolved successfully — partial or unparseable edges are
    silently dropped (logged at debug) rather than injected as broken hints.
    """
    if not rels_agtype:
        return []

    vertex_names = _parse_vertex_names(nodes_agtype)
    if not vertex_names:
        # No nodes returned — cannot resolve table names for any edge.
        # This should not normally happen (nodes(path) and relationships(path)
        # are requested together), but degrade gracefully rather than crash.
        logger.debug("AGE join path: no vertex names parsed from nodes(path) output.")

    results: list[dict] = []
    for obj in _split_top_level_objects(rels_agtype):
        start_id = _extract_int_field(obj, "start_id")
        end_id   = _extract_int_field(obj, "end_id")
        props    = _extract_properties(obj)

        from_col = props.get("from_column", "")
        to_col   = props.get("to_column", "")
        from_tbl = vertex_names.get(start_id, "") if start_id else ""
        to_tbl   = vertex_names.get(end_id, "")   if end_id   else ""

        if from_tbl and to_tbl and from_col and to_col:
            results.append({
                "from_table":        from_tbl,
                "from_column":       from_col,
                "to_table":          to_tbl,
                "to_column":         to_col,
                "relationship_type": props.get("relationship_type", "many-to-one"),
            })
        else:
            logger.debug(
                "Dropping incomplete AGE edge: from_table=%r from_column=%r "
                "to_table=%r to_column=%r (start_id=%s end_id=%s)",
                from_tbl, from_col, to_tbl, to_col, start_id, end_id,
            )

    return results
