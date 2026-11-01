"""
tests/test_schema_exploration_isolation.py
───────────────────────────────────────────
Structural proof that `@schema-exploration` can never touch a target
datasource, three ways:

  1. IMPORT GRAPH — every `app.*` module reachable by import from the package
     (and from its graph node) is walked with `ast`; none may be a module that
     opens datasource connections, and neither driver library may appear.
  2. RUNTIME — the pipeline runs end to end with the connection pool and the
     SQL executor monkeypatched to RAISE, and a FakeDB that fails on any
     statement that is not a metadata SELECT.
  3. GRAPH — the only edge out of the schema_exploration node is END.
"""
from __future__ import annotations

import ast
import asyncio
import importlib.util
import pathlib

from app.modules.nl_query.agent.graph import get_graph
from app.modules.nl_query.schema_exploration import service
from app.modules.nl_query.schema_exploration.config import SchemaExplorationConfig

from schema_exploration_fakes import DS_ID, SCHEMA, TENANT, FakeDB, fake_embeddings, good_reply, make_get_chat, scope_for, user_with

API_ROOT = pathlib.Path(__file__).resolve().parents[1]

FORBIDDEN_MODULES = (
    "app.core.datasource_pool",
    "app.modules.nl_query.executor",
    "app.modules.nl_query.executors",
    "app.modules.datasources.schema_inspector",
    "app.modules.datasources.drivers",
    "app.modules.datasources.connection_tester",
    "app.modules.datasources.service",
    "app.modules.knowledge_graph.containment_verifier",
    "app.modules.annotations.deviation_detector",
    "app.modules.nl_query.agent.nodes.context_loader",
    "app.modules.nl_query.agent.nodes.sql_executor",
)
FORBIDDEN_LIBS = ("oracledb", "pyodbc")

ROOTS = (
    "app.modules.nl_query.schema_exploration",
    "app.modules.nl_query.agent.nodes.schema_exploration_node",
)


def _module_path(name: str) -> pathlib.Path | None:
    rel = pathlib.Path(*name.split("."))
    for candidate in (API_ROOT / rel.with_suffix(".py"), API_ROOT / rel / "__init__.py"):
        if candidate.exists():
            return candidate
    return None


def _imports_of(path: pathlib.Path, package: str) -> set[str]:
    """Module names imported by a file — top-level AND inside functions (lazy imports count)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:   # relative import
                base = package.rsplit(".", node.level - 1)[0] if node.level > 1 else package
                names.add(f"{base}.{node.module}" if node.module else base)
            elif node.module:
                names.add(node.module)
                # `from pkg import mod` may name a submodule — try it too.
                names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def reachable_app_modules(roots) -> set[str]:
    seen: set[str] = set()
    stack = list(roots)
    while stack:
        name = stack.pop()
        if name in seen or not name.startswith("app"):
            continue
        path = _module_path(name)
        if path is None:
            continue
        seen.add(name)
        package = name if path.name == "__init__.py" else name.rsplit(".", 1)[0]
        for imported in _imports_of(path, package):
            if imported.startswith("app"):
                stack.append(imported)
            elif imported.split(".")[0] in FORBIDDEN_LIBS:
                raise AssertionError(f"{name} imports {imported}")
    return seen


def test_import_graph_has_no_path_to_a_datasource_connection():
    reachable = reachable_app_modules(ROOTS)
    assert "app.modules.nl_query.schema_exploration.service" in reachable        # the walk works
    offenders = sorted(m for m in reachable if any(m == f or m.startswith(f + ".") for f in FORBIDDEN_MODULES))
    assert offenders == [], f"schema_exploration reaches datasource code via: {offenders}"


def test_forbidden_modules_are_real_so_the_list_cannot_rot():
    # If one of these is ever renamed, this test (not just the one above)
    # should fail, so the isolation check cannot pass vacuously.
    for name in FORBIDDEN_MODULES:
        assert importlib.util.find_spec(name) is not None, name


class _StrictFakeDB(FakeDB):
    """Fails on anything but a metadata SELECT."""
    METADATA_TABLES = ("datasources", "table_annotations", "column_annotations", "table_relationships",
                       "m3_column_embeddings", "m3_code_lookup_sources",
                       "m3_table_embeddings", "kg_column_embeddings")

    async def execute(self, stmt, params=None):
        sql = " ".join(str(stmt).split())
        assert sql.upper().startswith(("SELECT", "WITH")), sql
        assert any(t in sql for t in self.METADATA_TABLES), sql
        return await super().execute(stmt, params)


def test_runtime_never_touches_pool_or_executor(monkeypatch):
    import app.core.datasource_pool as pool_mod
    import app.modules.nl_query.executor as executor_mod

    def boom(*_a, **_k):
        raise AssertionError("target datasource was touched")

    async def aboom(*_a, **_k):
        raise AssertionError("target datasource was touched")

    monkeypatch.setattr(pool_mod.DatasourcePoolManager, "_get_pool", aboom)
    monkeypatch.setattr(pool_mod.DatasourcePoolManager, "connection", boom)
    monkeypatch.setattr(executor_mod, "execute_sql", aboom)

    cfg = SchemaExplorationConfig(
        table_top_k=20, column_top_k=40, channel_depth=30, seed_tables=6, graph_max_depth=2, graph_max_nodes=40,
        context_token_budget=6000, max_columns_per_table=40, llm_timeout_seconds=5.0, llm_max_tokens=500)
    db = _StrictFakeDB()
    resp = asyncio.run(service.explore(
        question="which tables hold branch information and how do they relate to accounts?",
        datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT, user_id="u1",
        scope=scope_for(user_with(["BRANCH", "ACCOUNTS", "CUSTOMER", "REGION"])), db=db, cfg=cfg,
        get_chat_fn=make_get_chat([good_reply()]), embeddings_factory=fake_embeddings, audit=False))
    assert resp.tables
    assert db.statements                                     # metadata WAS read


def test_graph_node_is_a_dead_end():
    edges = {(e.source, e.target) for e in get_graph().get_graph().edges}
    assert {t for s, t in edges if s == "schema_exploration"} == {"__end__"}
