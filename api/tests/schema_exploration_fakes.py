"""
tests/schema_exploration_fakes.py
──────────────────────────────────
Shared test doubles for the `@schema-exploration` pipeline — a small banking
schema held in memory, and a FakeDB that answers the package's metadata
queries by APPLYING THE SAME PREDICATES THE SQL ENCODES (grant filter, stale
filter, restricted-column filter), so a test fails both if a query stops
filtering AND if a predicate is dropped from the SQL text. Same technique as
tests/test_schema_exploration_permissions.py.

No real database, no real model, no real embedder — and nothing here can
reach a target datasource, which the isolation test additionally proves.
"""
from __future__ import annotations

import json
import re
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, Optional

from app.modules.nl_query.schema_exploration.access import AccessScope, resolve_scope_for_user

DS_ID = "00000000-0000-0000-0000-00000000c0de"
DS_NAME = "corebank"
SCHEMA = "CBS"
TENANT = "t1"

# ── The world ────────────────────────────────────────────────────────────────

TABLES: dict[str, dict[str, Any]] = {
    "BRANCH":         {"description": "Bank branches (one row per branch office)", "stale": False},
    "ACCOUNTS":       {"description": "Customer deposit and loan accounts", "stale": False},
    "CUSTOMER":       {"description": "Customer master (KYC identity)", "stale": False},
    "REGION":         {"description": "Geographic regions grouping branches", "stale": False},
    "SALARY_SECRETS": {"description": "Executive compensation", "stale": False},
    "OLD_BRANCH":     {"description": "Removed long ago", "stale": True},
    # Column-only table: no table_annotations row, columns only.
}

def _c(table, column, data_type="VARCHAR2(20)", nullable=True, pk=False, fk=False,
       annotation=None, pii=False, tag=None, stale=False, **structured):
    row = {
        "table_name": table, "column_name": column, "data_type": data_type,
        "is_nullable": nullable, "is_primary_key": pk, "is_foreign_key": fk,
        "annotation": annotation, "pii_flag": pii, "sensitivity_tag": tag, "is_stale": stale,
        # Structured metadata (migration 0021) and data-quality flags (C1).
        "business_description": None, "synonyms": None, "semantic_role": None, "unit": None,
        "temporal_role": None, "value_semantics": None, "data_quality_flag": None, "coverage_note": None,
        "extended_annotation": None,
    }
    row.update(structured)
    return row

COLUMNS: list[dict[str, Any]] = [
    _c("BRANCH", "BR_CD", "VARCHAR2(5)", False, pk=True, annotation="Branch code", tag="public"),
    _c("BRANCH", "BR_NAME", "VARCHAR2(60)", annotation="Branch name", tag="public"),
    _c("BRANCH", "REGION_CD", "VARCHAR2(5)", fk=True, annotation="Region code of the branch"),
    _c("BRANCH", "OPEN_DT", "DATE", annotation="Date the branch opened"),
    _c("ACCOUNTS", "ACCT_NO", "VARCHAR2(16)", False, pk=True, annotation="Account number", tag="internal"),
    _c("ACCOUNTS", "BR_CD", "VARCHAR2(5)", False, fk=True, annotation="Owning branch", tag="public"),
    _c("ACCOUNTS", "CUST_ID", "NUMBER", False, fk=True, annotation="Account holder"),
    _c("ACCOUNTS", "BALANCE", "NUMBER(18,2)", annotation="Current balance", tag="confidential"),
    _c("CUSTOMER", "CUST_ID", "NUMBER", False, pk=True, annotation="Customer identifier"),
    _c("CUSTOMER", "CUST_NAME", "VARCHAR2(120)", annotation="Full legal name", pii=True, tag="confidential"),
    _c("CUSTOMER", "NID", "VARCHAR2(17)", annotation="National ID number", pii=True, tag="restricted"),
    _c("CUSTOMER", "PHONE", "VARCHAR2(20)", annotation="Mobile number", pii=True),
    _c("REGION", "REGION_CD", "VARCHAR2(5)", False, pk=True, annotation="Region code"),
    _c("REGION", "REGION_NAME", "VARCHAR2(60)", annotation="Region name"),
    _c("SALARY_SECRETS", "ACCT_NO", "VARCHAR2(16)", pk=True, annotation="Payroll account"),
    _c("SALARY_SECRETS", "CUST_ID", "NUMBER", fk=True, annotation="Executive"),
    _c("SALARY_SECRETS", "AMOUNT", "NUMBER", annotation="Compensation", tag="restricted"),
    _c("OLD_BRANCH", "BR_CD", "VARCHAR2(5)", annotation="Old branch code", stale=True),
    _c("AUDIT_TRAIL", "EVENT_ID", "NUMBER", pk=True, annotation="Audit event"),   # column-only table
]

RELATIONSHIPS: list[dict[str, Any]] = [
    {"from_table": "ACCOUNTS", "from_column": "BR_CD", "to_table": "BRANCH", "to_column": "BR_CD",
     "relationship_type": "many-to-one", "discovery_method": "fk_constraint", "join_condition": None},
    {"from_table": "ACCOUNTS", "from_column": "CUST_ID", "to_table": "CUSTOMER", "to_column": "CUST_ID",
     "relationship_type": "many-to-one", "discovery_method": "fk_constraint", "join_condition": None},
    {"from_table": "BRANCH", "from_column": "REGION_CD", "to_table": "REGION", "to_column": "REGION_CD",
     "relationship_type": "many-to-one", "discovery_method": "value_overlap_verified", "join_condition": None},
    {"from_table": "SALARY_SECRETS", "from_column": "ACCT_NO", "to_table": "ACCOUNTS", "to_column": "ACCT_NO",
     "relationship_type": "one-to-one", "discovery_method": "fk_constraint", "join_condition": None},
    {"from_table": "SALARY_SECRETS", "from_column": "CUST_ID", "to_table": "CUSTOMER", "to_column": "CUST_ID",
     "relationship_type": "many-to-one", "discovery_method": None, "join_condition": None},
    # Duplicate row (the real table has no unique constraint) — must collapse.
    {"from_table": "ACCOUNTS", "from_column": "BR_CD", "to_table": "BRANCH", "to_column": "BR_CD",
     "relationship_type": "many-to-one", "discovery_method": "fk_constraint", "join_condition": None},
    # Edge to a stale table — must never appear.
    {"from_table": "OLD_BRANCH", "from_column": "BR_CD", "to_table": "BRANCH", "to_column": "BR_CD",
     "relationship_type": "one-to-one", "discovery_method": "manual", "join_condition": None},
]

# Simulated ranking of the vector channels (what the index would return).
VECTOR_ORDER = {
    "document": ["BRANCH", "ACCOUNTS", "SALARY_SECRETS", "CUSTOMER", "REGION"],
    "heading":  ["BRANCH", "REGION", "ACCOUNTS", "SALARY_SECRETS", "CUSTOMER"],
    "lexical":  ["BRANCH", "ACCOUNTS"],
    "column_vector": [("BRANCH", "BR_NAME"), ("BRANCH", "BR_CD"), ("ACCOUNTS", "BR_CD"),
                      ("SALARY_SECRETS", "AMOUNT"), ("CUSTOMER", "NID")],
}


# ── FakeDB ───────────────────────────────────────────────────────────────────

class _Result:
    def __init__(self, rows: list[dict]):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return list(self._rows)

    def first(self):
        if not self._rows:
            return None
        return tuple(self._rows[0].values())


class FakeDB:
    """Answers the package's metadata SQL from the in-memory world."""

    def __init__(self, *, tables=None, columns=None, relationships=None, vector_order=None, ds_name=DS_NAME,
                 lookups=None, fail_on=()):
        self.tables = dict(tables if tables is not None else TABLES)
        self.columns = list(columns if columns is not None else COLUMNS)
        self.relationships = list(relationships if relationships is not None else RELATIONSHIPS)
        self.vector_order = dict(vector_order if vector_order is not None else VECTOR_ORDER)
        self.ds_name = ds_name
        # m3_code_lookup_sources rows: {"table_name", "code_column", ...}.
        self.lookups = list(lookups or [])
        # SQL fragments that make execute() raise (a missing table, say).
        self.fail_on = tuple(fail_on)
        self.statements: list[tuple[str, dict]] = []
        self.savepoints = 0

    async def execute(self, stmt, params=None):
        sql = " ".join(str(stmt).split())
        params = dict(params or {})
        self.statements.append((sql, params))
        for fragment in self.fail_on:
            if fragment in sql:
                raise RuntimeError(f"FakeDB: simulated failure on {fragment}")
        return _Result(self._dispatch(sql, params))

    @asynccontextmanager
    async def begin_nested(self):
        # A SAVEPOINT: counted; an exception inside propagates exactly like
        # SQLAlchemy's, and the caller decides whether to swallow it.
        self.savepoints += 1
        yield self

    # ── predicates, mirrored from the SQL ───────────────────────────────────
    @staticmethod
    def _table_ok(name: str, sql: str, params: dict) -> bool:
        if "ANY(:allowed_upper)" in sql and name.upper() not in {a.upper() for a in params["allowed_upper"]}:
            return False
        if "ANY(:names)" in sql and name.upper() not in {n.upper() for n in params["names"]}:
            return False
        return True

    def _table_stale(self, name: str) -> bool:
        return bool(self.tables.get(name, {}).get("stale"))

    @staticmethod
    def _exact_allowed(name: str, sql: str, params: dict) -> bool:
        # trusted_graph's exact-case grant (`table_name=ANY(:allowed)`).
        return "ANY(:allowed)" not in sql or name in set(params.get("allowed") or ())

    def _column_ok(self, col: dict, sql: str, params: dict) -> bool:
        if not self._table_ok(col["table_name"], sql, params):
            return False
        if "is_stale = false" in sql and (col["is_stale"] or self._table_stale(col["table_name"])):
            return False
        if "IS DISTINCT FROM 'restricted'" in sql and params.get("hide_restricted") and col["sensitivity_tag"] == "restricted":
            return False
        return True

    def _known_tables(self, sql: str, params: dict) -> list[str]:
        names: list[str] = []
        for t, meta in self.tables.items():
            if "is_stale = false" in sql and meta["stale"]:
                continue
            if self._table_ok(t, sql, params):
                names.append(t)
        for c in self.columns:
            if self._column_ok(c, sql, params) and c["table_name"] not in names:
                names.append(c["table_name"])
        return sorted(names)

    # ── dispatch ────────────────────────────────────────────────────────────
    def _dispatch(self, sql: str, params: dict) -> list[dict]:
        if "FROM datasources" in sql:
            return [{"name": self.ds_name}] if self.ds_name else []

        # trusted_graph.load_column_visibility: non-stale columns of non-stale
        # tables, exact-case grant; governance is applied in Python there.
        if "c.sensitivity_tag,c.data_type FROM column_annotations c" in sql:
            return [
                {k: c[k] for k in ("table_name", "column_name", "sensitivity_tag", "data_type")}
                for c in self.columns
                if not c["is_stale"] and not self._table_stale(c["table_name"])
                and self._exact_allowed(c["table_name"], sql, params)
            ]

        # trusted_graph.load_trusted_relationships: approved methods, exact-case grant.
        if "FROM table_relationships r" in sql:
            out = []
            for i, r in enumerate(self.relationships):
                if r.get("discovery_method") not in params.get("methods", ()):
                    continue
                if not (self._exact_allowed(r["from_table"], sql, params)
                        and self._exact_allowed(r["to_table"], sql, params)):
                    continue
                out.append({"id": f"00000000-0000-0000-0000-{i:012d}", "is_discovered": False, **r})
            return out

        if "FROM m3_code_lookup_sources" in sql:
            names = {n.upper() for n in params.get("names", ())}
            return [dict(row) for row in self.lookups if row["table_name"].upper() in names]

        if "FROM m3_column_embeddings" in sql:
            by_key = {(c["table_name"], c["column_name"]): c for c in self.columns}
            out = []
            for t, c in self.vector_order.get("m3_column_vector", []):
                col = by_key.get((t, c))
                if col and self._column_ok(col, sql, params):
                    out.append({"table_name": t, "column_name": c})
            return out[: params.get("col_k", 40)]

        if "FROM kg_column_embeddings" in sql:
            by_key = {(c["table_name"], c["column_name"]): c for c in self.columns}
            out = []
            for t, c in self.vector_order.get("column_vector", []):
                col = by_key.get((t, c))
                if col and self._column_ok(col, sql, params):
                    out.append({"table_name": t, "column_name": c})
            return out[: params.get("col_k", 40)]

        if sql.startswith("WITH t AS") and "u AS (" in sql:
            return self._table_lexical(sql, params)
        if sql.startswith("WITH t AS"):
            return self._column_lexical(sql, params)

        if "FROM m3_table_embeddings" in sql:
            if "heading_embedding IS NOT NULL" in sql:
                order = self.vector_order["heading"]
            elif "ts_rank_cd" in sql:
                order = self.vector_order["lexical"]
            else:
                order = self.vector_order["document"]
            return [{"table_name": t} for t in order if self._table_ok(t, sql, params)][: params.get("k", 30)]

        if sql.startswith("SELECT table_name, description, business_description"):
            return [
                {"table_name": t, "description": m.get("description"),
                 **{k: m.get(k) for k in ("business_description", "synonyms", "grain", "semantic_role",
                                          "business_domains", "extended_annotation", "data_quality_flag",
                                          "coverage_note")}}
                for t, m in self.tables.items()
                if self._table_ok(t, sql, params) and not ("is_stale = false" in sql and m["stale"])
            ]

        if "FROM column_annotations" in sql and "sensitivity_tag FROM column_annotations" in sql:
            rows = [dict(c) for c in self.columns if self._column_ok(c, sql, params)]
            rows.sort(key=lambda c: (c["table_name"], not c["is_primary_key"], not c["is_foreign_key"], c["column_name"]))
            return rows

        if "UNION" in sql:
            names = self._known_tables(sql, params)
            if "LIKE ANY(CAST(:patterns" in sql:
                pats = [p.strip("%") for p in params["patterns"]]
                names = [n for n in names if any(p in n.upper() for p in pats)]
                names.sort(key=lambda n: (len(n), n))
                return [{"table_name": n} for n in names[: params.get("k", 30)]]
            return [{"table_name": n} for n in names]

        raise AssertionError(f"FakeDB: unexpected SQL: {sql[:160]}")

    def _column_lexical(self, sql: str, params: dict) -> list[dict]:
        pairs = list(zip([t.upper() for t in params["terms"]], params["roots"]))
        rows = []
        for c in self.columns:
            if not self._column_ok(c, sql, params):
                continue
            name = c["column_name"].upper()
            prose = ((c["annotation"] or "") + " " + (c.get("business_description") or "") + " "
                     + (c.get("semantic_role") or "") + " " + (c.get("unit") or "") + " "
                     + (c.get("temporal_role") or "")).upper()
            # Extended notes and value semantics match at a word start only.
            notes = ((c.get("extended_annotation") or "") + " "
                     + (json.dumps(c.get("value_semantics")) if c.get("value_semantics") else "")).upper()
            syn = json.dumps(c.get("synonyms")).upper() if c.get("synonyms") else ""
            roots, name_hit, syn_hit = set(), False, False
            for term, root in pairs:
                part_hit = any(2 <= len(p) <= len(term) - 1 and term.startswith(p) for p in name.split("_"))
                word = re.search(r"\b" + re.escape(term), notes) is not None
                if term in name or term in syn or term in prose or part_hit or word:
                    roots.add(root)
                    name_hit = name_hit or (term in name)
                    syn_hit = syn_hit or (term in syn)
            if roots:
                rows.append({"table_name": c["table_name"], "column_name": c["column_name"],
                             "hits": len(roots), "name_hit": name_hit, "synonym_hit": syn_hit})
        rows.sort(key=lambda r: (not r["name_hit"], not r["synonym_hit"], -r["hits"], len(r["column_name"]),
                                 r["table_name"], r["column_name"]))
        return rows[: params.get("col_k", 40)]

    def _table_lexical(self, sql: str, params: dict) -> list[dict]:
        pairs = list(zip([t.upper() for t in params["terms"]], params["roots"]))
        units = []
        for t, m in self.tables.items():
            if m["stale"] or not self._table_ok(t, sql, params):
                continue
            prose = " ".join(m.get(k) or "" for k in ("description", "business_description", "grain",
                                                      "semantic_role", "extended_annotation")).upper()
            identity = (json.dumps(m.get("synonyms") or "") + " " + json.dumps(m.get("business_domains") or "")).upper()
            units.append((t, prose, identity))
        for c in self.columns:
            t = c["table_name"]
            if t in self.tables or any(u[0] == t for u in units) or not self._column_ok(c, sql, params):
                continue
            units.append((t, "", ""))
        rows = []
        for t, prose, identity in units:
            roots, name_hit, syn_hit = set(), False, False
            for term, root in pairs:
                # Mirrors PostgreSQL `prose ~ ('\m' || term)`: a word start.
                word = re.search(r"\b" + re.escape(term), prose) is not None
                if term in t.upper() or term in identity or word:
                    roots.add(root)
                    name_hit = name_hit or term in t.upper()
                    syn_hit = syn_hit or term in identity
            if roots:
                rows.append({"table_name": t, "hits": len(roots), "name_hit": name_hit, "synonym_hit": syn_hit})
        rows.sort(key=lambda r: (not r["name_hit"], not r["synonym_hit"], -r["hits"], len(r["table_name"]),
                                 r["table_name"]))
        return rows[: params.get("k", 30)]


# ── Users / scopes ───────────────────────────────────────────────────────────

def user_with(tables: Optional[list[str]] = None, *, admin=False, ds=True, restricted=False, confidential=False) -> dict:
    client_roles = []
    if ds:
        client_roles.append(f"feat:{DS_NAME}:read")
    for t in tables or []:
        client_roles.append(f"{DS_NAME}:table:{t}:read")
    if restricted:
        client_roles.append(f"{DS_NAME}:column:restricted:read")
    if confidential:
        client_roles.append(f"{DS_NAME}:column:confidential:read")
    return {"id": "u1", "tenant_id": TENANT, "roles": ["insightx-admin"] if admin else [], "client_roles": client_roles}


def scope_for(user: dict, ds_name: Optional[str] = DS_NAME) -> AccessScope:
    return resolve_scope_for_user(user, datasource_id=DS_ID, datasource_name=ds_name)


# ── LLM + embeddings doubles ─────────────────────────────────────────────────

class FakeLLM:
    def __init__(self, replies: list[Any]):
        self.replies = list(replies)
        self.calls: list[list[Any]] = []

    async def ainvoke(self, messages):
        self.calls.append(list(messages))
        reply = self.replies.pop(0) if self.replies else self.replies_default()
        if isinstance(reply, Exception):
            raise reply
        if not isinstance(reply, str):
            reply = json.dumps(reply)
        return SimpleNamespace(content=reply)

    @staticmethod
    def replies_default():
        return json.dumps({"summary": "", "tables": [], "relationships": [], "join_paths": [],
                           "confidence": "low", "caveats": [], "request_expansion": []})


def make_get_chat(replies: list[Any]):
    """An async get_chat stand-in; `.llm` exposes the FakeLLM for assertions."""
    llm = FakeLLM(replies)
    calls: list[dict] = []

    async def get_chat(**kwargs):
        calls.append(kwargs)
        return llm

    get_chat.llm = llm          # type: ignore[attr-defined]
    get_chat.calls = calls      # type: ignore[attr-defined]
    return get_chat


async def fake_embeddings(**_kwargs):
    return SimpleNamespace(aembed_query=_embed)


async def _embed(_text: str):
    return [0.1, 0.2, 0.3]


async def failing_embeddings(**_kwargs):
    raise RuntimeError("embedding host down")


def good_reply(**overrides) -> dict:
    """A realistic model answer to 'which tables hold branch information and how do they relate to accounts?'"""
    base = {
        "summary": "Branch information lives in BRANCH (code, name, region). ACCOUNTS links to it through BR_CD.",
        "tables": [
            {"table_name": "BRANCH", "purpose": "branch master", "relevance": "primary",
             "columns": [{"column_name": "BR_CD", "why_relevant": "branch key"},
                         {"column_name": "BR_NAME", "why_relevant": "display name"}]},
            {"table_name": "ACCOUNTS", "purpose": "accounts carry the owning branch", "relevance": "supporting",
             "columns": [{"column_name": "BR_CD", "why_relevant": "foreign key to BRANCH"}]},
        ],
        "relationships": [
            {"from_table": "ACCOUNTS", "from_column": "BR_CD", "to_table": "BRANCH", "to_column": "BR_CD",
             "explanation": "each account belongs to one branch"},
        ],
        "join_paths": [{"description": "accounts to branch", "path": ["ACCOUNTS", "BRANCH"]}],
        "confidence": "high",
        "caveats": [],
        "request_expansion": [],
    }
    base.update(overrides)
    return base
