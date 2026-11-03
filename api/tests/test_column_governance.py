"""
tests/test_column_governance.py
───────────────────────────────
Guards column-level data governance: the four `sensitivity_tag` tiers, the
orthogonal `pii_flag`, the two clearance roles, and the kill switch.

WHY THIS FILE EXISTS AT ALL
───────────────────────────
There were NO tests for governance. Not one. That is the direct reason it sat
100% inert in production while the UI went on offering four sensitivity levels
and a Grafana dashboard went on counting restricted columns — nothing went red,
so nothing said so.

It was disabled by two independent edits: an unconditional `return _EMPTY` as
the first statement of `load_governance()` (which killed layers 2 and 3, since
both consume the object it returns) and three commented-out SQL clauses in
context_builder (which killed layer 1).

The REASON for the disablement was real and is the bug most of these tests
pin: restriction used to be matched on a BARE column name across the whole
schema, so tagging `applicant.name` restricted also restricted `country.name`,
`district.name`, `role.name` — measured, 10 tables on EKYC, and `PYEMPNAM`
across 5 HR tables. The concept was sound; the matcher was not.

Pure — no database, no LLM. `_strip_comments` before every source assertion,
because the comments deliberately quote the code they replaced.
"""
from __future__ import annotations

import ast
import inspect
import textwrap

import pytest

from app.core.clearance import (
    Clearance,
    column_clearance_role,
    column_clearance_roles,
)
from app.core.guards import get_data_clearance
from app.modules.nl_query.column_governance import (
    MASK_PLACEHOLDER,
    TIER_CONFIDENTIAL,
    TIER_RESTRICTED,
    build_governance,
    hide_restricted_columns,
    load_governance,
    mask_rows,
)
from app.modules.nl_query.sql_validator import (
    find_restricted_columns,
    map_output_columns,
)


def _strip_comments(src: str) -> str:
    return "\n".join(
        line for line in src.splitlines() if not line.lstrip().startswith("#")
    )


def _row(table, column, *, tag=None, pii=False):
    return {"table_name": table, "column_name": column,
            "sensitivity_tag": tag, "pii_flag": pii}


# The live EKYC/HR classification this was measured against.
EKYC_ROWS = [
    _row("applicant", "name", tag=TIER_RESTRICTED, pii=True),
    _row("applicant", "nid", tag=TIER_CONFIDENTIAL, pii=True),
    _row("applicant", "dob", tag=TIER_CONFIDENTIAL),
    _row("user", "password", tag=TIER_RESTRICTED),
    _row("country", "name"),
    _row("district", "name"),
    _row("role", "name"),
]


# ── The regression: bare-name matching across tables ─────────────────────────

def test_bare_name_collision_does_not_cross_tables():
    """
    THE bug that got this feature switched off.

    `applicant.name` is tagged restricted. Under the old flat set that also
    added the bare name "name", `country.name`, `district.name` and `role.name`
    all became restricted too — 10 tables on the real EKYC schema — so ordinary
    questions started being refused and enforcement was disabled wholesale.
    """
    g = build_governance(EKYC_ROWS)
    assert g.is_restricted_column("name", "applicant")
    for innocent in ("country", "district", "role"):
        assert not g.is_restricted_column("name", innocent), (
            f"{innocent}.name is restricted because applicant.name is — the "
            f"schema-wide bare-name matching is back"
        )


def test_bare_name_collision_does_not_cross_tables_for_masking_either():
    """Same collision, at the output layer. `country.name` must come back in clear."""
    g = build_governance(EKYC_ROWS)
    assert g.should_mask("name", "applicant")
    assert not g.should_mask("name", "country")


def test_hr_pyempnam_does_not_leak_across_tables():
    """The 5-table HR case, with mixed casing to pin case-insensitivity."""
    rows = [_row("PYATNLOG", "PYEMPNAM", tag=TIER_RESTRICTED)]
    g = build_governance(rows)
    assert g.is_restricted_column("pyempnam", "pyatnlog")
    assert g.is_restricted_column("PYEMPNAM", "PYATNLOG")
    assert not g.is_restricted_column("PYEMPNAM", "PYEMPMAS")


def test_unknown_table_is_never_restricted():
    """
    Strict by design. Resolving which table an unqualified column belongs to is
    find_restricted_columns' job — it has the AST. Guessing here is what caused
    the collision above.
    """
    g = build_governance(EKYC_ROWS)
    assert not g.is_restricted_column("name", None)
    assert not g.is_restricted_column("name", "")


# ── The two levels ───────────────────────────────────────────────────────────

def test_untagged_column_is_ungoverned():
    assert build_governance([_row("t", "a")]).is_empty


def test_confidential_masks_but_does_not_block():
    """The tier that makes 'count customers per district' work over sensitive data."""
    g = build_governance([_row("applicant", "nid", tag=TIER_CONFIDENTIAL)])
    assert not g.is_restricted_column("nid", "applicant"), (
        "confidential must stay usable in WHERE / JOIN / GROUP BY"
    )
    assert g.should_mask("nid", "applicant")


def test_restricted_blocks_and_masks():
    """Masking is the backstop for a `SELECT *` that layer 2 could not see."""
    g = build_governance([_row("user", "password", tag=TIER_RESTRICTED)])
    assert g.is_restricted_column("password", "user")
    assert g.should_mask("password", "user")


def test_pii_flag_masks_regardless_of_tier():
    """Orthogonal axis: personal data with no tag is still masked."""
    g = build_governance([_row("t", "email", pii=True)])
    assert g.should_mask("email", "t"), "pii_flag ignored on an untagged column"
    assert not g.is_restricted_column("email", "t"), (
        "pii_flag must mask, never block — counting people is legitimate"
    )


# ── Clearance ────────────────────────────────────────────────────────────────

def test_confidential_clearance_unmasks():
    g = build_governance(EKYC_ROWS, Clearance(confidential=True))
    assert not g.should_mask("nid", "applicant")


def test_restricted_clearance_unblocks():
    g = build_governance(EKYC_ROWS, Clearance(restricted=True))
    assert not g.is_restricted_column("name", "applicant")


def test_restricted_clearance_alone_reads_restricted_columns_fully():
    """
    2026-11-01: each role unlocks its own level completely. The restricted role
    makes a restricted column visible, queryable AND readable — including
    applicant.name, which is also PII-flagged: restricted is the higher level.
    It does not unlock confidential columns, which need their own role.
    """
    g = build_governance(EKYC_ROWS, Clearance(restricted=True))
    assert not g.is_restricted_column("name", "applicant")
    assert not g.should_mask("name", "applicant")
    assert not g.should_mask("password", "user")
    assert g.should_mask("nid", "applicant")
    assert g.should_mask("dob", "applicant")


def test_confidential_clearance_alone_does_not_unlock_restricted():
    g = build_governance(EKYC_ROWS, Clearance(confidential=True))
    assert g.is_restricted_column("name", "applicant")
    assert g.should_mask("name", "applicant")
    assert not g.should_mask("nid", "applicant")


def test_both_grants_clear_everything():
    assert build_governance(EKYC_ROWS, Clearance(True, True)).is_empty


DS = "ERA HR DB"


def test_role_names_are_per_datasource_and_exactly_two():
    """Two roles per datasource, whatever its column count; the datasource is in the name."""
    assert column_clearance_role(DS, "confidential") == "ERA HR DB:column:confidential:read"
    assert column_clearance_role(DS, "restricted") == "ERA HR DB:column:restricted:read"
    assert sorted(column_clearance_roles(DS)) == [
        "ERA HR DB:column:confidential:read", "ERA HR DB:column:restricted:read",
    ]
    with pytest.raises(ValueError):
        column_clearance_role(DS, "public")


def test_admin_has_full_clearance_like_the_table_bypass():
    """Product decision 2026-11-01: insightx-admin sees everything, on every datasource."""
    admin = {"roles": ["insightx-admin"], "client_roles": []}
    assert get_data_clearance(admin, DS) == Clearance.full()
    assert get_data_clearance(admin, None) == Clearance.full()


def test_absent_identity_gets_no_clearance():
    """
    The external-API path. Note the asymmetry with allowed_tables, where None
    means UNRESTRICTED — a missing identity must never widen visibility.
    """
    for caller in (None, {}, {"client_roles": []}):
        assert get_data_clearance(caller, DS) == Clearance.none()


def test_roles_map_to_the_right_grants():
    cl = get_data_clearance({"client_roles": [column_clearance_role(DS, "confidential")]}, DS)
    assert cl.confidential and not cl.restricted
    cl = get_data_clearance({"client_roles": [column_clearance_role(DS, "restricted")]}, DS)
    assert cl.restricted and not cl.confidential


def test_a_grant_on_one_datasource_never_unlocks_another():
    user = {"client_roles": list(column_clearance_roles("EKYC DB"))}
    assert get_data_clearance(user, DS) == Clearance.none()
    assert get_data_clearance(user, "EKYC DB") == Clearance.full()
    assert get_data_clearance(user, None) == Clearance.none()


def test_old_global_clearance_roles_are_no_longer_read():
    user = {"client_roles": ["data:confidential:read", "data:restricted:read"]}
    assert get_data_clearance(user, DS) == Clearance.none()


def test_clearance_survives_the_graph_state_round_trip():
    """
    LangGraph checkpoints NLQueryState, so clearance travels as a dict of
    bools. If from_state/as_dict ever disagree, every node silently falls back
    to no clearance.
    """
    for cl in (Clearance.none(), Clearance(True, False),
               Clearance(False, True), Clearance(True, True)):
        assert Clearance.from_state({"clearance": cl.as_dict()}) == cl
    assert Clearance.from_state({}) == Clearance.none()
    assert Clearance.from_state(None) == Clearance.none()


# ── Kill switch ──────────────────────────────────────────────────────────────

def test_kill_switch_defaults_on():
    from app.core.config import Settings

    assert Settings().column_governance_enabled is True


def test_kill_switch_disables_layer_one(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "column_governance_enabled", False)
    for cl in (None, Clearance.none(), Clearance(True, True)):
        assert hide_restricted_columns(cl) is False


def test_hide_restricted_columns_truth_table(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "column_governance_enabled", True)
    assert hide_restricted_columns(None) is True
    assert hide_restricted_columns(Clearance.none()) is True
    assert hide_restricted_columns(Clearance(confidential=True)) is True
    assert hide_restricted_columns(Clearance(restricted=True)) is False


# ── The guard that would have caught the original regression ────────────────

@pytest.mark.parametrize("fn", [load_governance, hide_restricted_columns, mask_rows])
def test_no_unconditional_early_return(fn):
    """
    AST-based, not string-based, because the explanatory comment in
    load_governance quotes the very line it replaced — a substring check would
    be fooled by the prose documenting the fix.

    This is EXACTLY how governance became inert: someone put `return _EMPTY` at
    the top of load_governance. The whole product stopped enforcing anything
    and no test noticed.
    """
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    node = tree.body[0]
    body = node.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]  # skip the docstring
    assert body, f"{fn.__name__} has an empty body"
    assert not isinstance(body[0], ast.Return), (
        f"{fn.__name__} opens with an unconditional `return`, which is exactly "
        f"how column governance was silently switched off before. If it must be "
        f"disabled, use COLUMN_GOVERNANCE_ENABLED — that is visible in the "
        f"environment and reversible without a deploy."
    )


def test_load_governance_reads_the_kill_switch():
    src = _strip_comments(inspect.getsource(load_governance))
    assert "settings.column_governance_enabled" in src


# ── Layer 1: all four context queries ────────────────────────────────────────

def test_all_four_column_queries_filter_restricted():
    """
    Three of these were commented out; the fourth (get_known_columns) carried a
    comment claiming a filter it had never had — verified against git history.
    Comments are stripped first, which is the point: the clause used to be
    hiding in one.
    """
    from app.modules.nl_query import context_builder

    for fn in (context_builder.index_schema,
               context_builder.index_single_table,
               context_builder.get_known_columns,
               context_builder.build_schema_context):
        src = _strip_comments(inspect.getsource(fn))
        assert "sensitivity_tag IS DISTINCT FROM 'restricted'" in src, (
            f"{fn.__name__} no longer excludes restricted columns"
        )
        assert ":hide_restricted" in src, (
            f"{fn.__name__} hardcodes the filter instead of binding the "
            f"kill-switch/clearance predicate"
        )


def test_index_paths_are_built_at_the_strictest_setting():
    """
    m3_table_embeddings is ONE index shared by every caller, so it must not be
    built per-clearance — otherwise whoever reindexes last decides what every
    other user can retrieve.
    """
    from app.modules.nl_query import context_builder

    for fn in (context_builder.index_schema, context_builder.index_single_table):
        assert "clearance" not in inspect.signature(fn).parameters, (
            f"{fn.__name__} takes a clearance — the shared index must be built "
            f"at the strictest setting"
        )


def test_per_request_queries_take_clearance():
    from app.modules.nl_query import context_builder

    for fn in (context_builder.get_known_columns, context_builder.build_schema_context):
        assert "clearance" in inspect.signature(fn).parameters


def test_annotation_module_is_not_governed():
    """
    A compliance reviewer must still be able to SEE and change a tag they just
    set. Governance filters the NL-query context, never the annotation CRUD.
    """
    from app.modules.annotations import service as annotations_service

    src = inspect.getsource(annotations_service.get_table_annotations)
    assert "IS DISTINCT FROM 'restricted'" not in src


# ── Layer 2: reference rejection, against real sqlglot ───────────────────────

def _is_restricted():
    return build_governance(EKYC_ROWS).is_restricted_column


def test_single_table_query_resolves_the_unqualified_column():
    f = _is_restricted()
    assert find_restricted_columns("SELECT name FROM country", f) == []
    assert find_restricted_columns("SELECT name FROM applicant", f) == ["name"]


def test_alias_qualified_column_resolves():
    f = _is_restricted()
    sql = "SELECT c.name FROM country c JOIN applicant a ON a.country_id = c.id"
    assert find_restricted_columns(sql, f) == []
    sql = "SELECT a.name FROM country c JOIN applicant a ON a.country_id = c.id"
    assert find_restricted_columns(sql, f) == ["name"]


def test_ambiguous_unqualified_column_fails_closed_within_query_scope():
    """
    Over-checks only across the tables THIS query reads — not the schema. Such
    SQL is ambiguous to the engine too, so refusing costs nothing real.
    """
    sql = "SELECT name FROM country c JOIN applicant a ON a.country_id = c.id"
    assert find_restricted_columns(sql, _is_restricted()) == ["name"]


def test_where_clause_is_scanned_not_just_the_projection():
    """A restricted column in a WHERE leaks it just as effectively."""
    sql = "SELECT COUNT(*) FROM applicant WHERE name = 'x'"
    assert find_restricted_columns(sql, _is_restricted()) == ["name"]


def test_aliased_projection_is_caught():
    """`SELECT ssn AS x` is what layer 3 alone cannot see."""
    sql = "SELECT name AS x FROM applicant"
    assert find_restricted_columns(sql, _is_restricted()) == ["name"]


def test_unparseable_sql_fails_closed():
    with pytest.raises(ValueError):
        find_restricted_columns("this is not sql (((", _is_restricted())


def test_select_star_is_not_caught_by_layer_two():
    """Pins the documented handoff: sqlglot cannot expand `*` without a schema."""
    assert find_restricted_columns("SELECT * FROM applicant", _is_restricted()) == []


# ── Layer 3: output masking ──────────────────────────────────────────────────

def test_map_output_columns_binds_projection_to_source_table():
    bindings, tables, star = map_output_columns("SELECT name FROM applicant")
    assert bindings == {"name": {"applicant"}}
    assert tables == ["applicant"]
    assert star is False


def test_map_output_columns_flags_a_star():
    _bindings, tables, star = map_output_columns("SELECT * FROM applicant")
    assert star is True and tables == ["applicant"]


def test_map_output_columns_never_raises():
    """Opposite posture to layer 2: this feeds masking, not blocking."""
    assert map_output_columns("not sql (((") == ({}, [], True)


def test_computed_expression_binds_back_to_its_column():
    """
    Closes the residual gap the module docstring used to concede: a value
    derived from a governed column, under a name that matches nothing.
    """
    bindings, _t, _s = map_output_columns(
        "SELECT SUBSTR(name, 1, 1) AS initial FROM applicant"
    )
    assert bindings == {"initial": {"applicant"}}


def test_mask_rows_masks_only_the_governed_table():
    g = build_governance(EKYC_ROWS)
    src, tables, _ = map_output_columns("SELECT name FROM applicant")
    rows, masked = mask_rows(["name"], [["Rahim"]], g,
                             column_sources=src, query_tables=tables)
    assert rows == [[MASK_PLACEHOLDER]] and masked == ["name"]

    src, tables, _ = map_output_columns("SELECT name FROM country")
    rows, masked = mask_rows(["name"], [["Bangladesh"]], g,
                             column_sources=src, query_tables=tables)
    assert rows == [["Bangladesh"]] and masked == []


def test_select_star_masks_within_the_querys_tables_only():
    """
    Rung 2 of the ladder. No binding exists (sqlglot cannot expand `*`), so the
    scope is the query's own tables — not the whole schema, which is what made
    a country name redact.
    """
    g = build_governance(EKYC_ROWS)
    _b, tables, star = map_output_columns("SELECT * FROM country")
    assert star
    rows, masked = mask_rows(["name"], [["Bangladesh"]], g, query_tables=tables)
    assert rows == [["Bangladesh"]] and masked == []

    _b, tables, _ = map_output_columns("SELECT * FROM applicant")
    rows, masked = mask_rows(["name"], [["Rahim"]], g, query_tables=tables)
    assert rows == [[MASK_PLACEHOLDER]]


def test_mask_rows_falls_back_to_bare_names_when_nothing_is_known():
    """
    Rung 3, reached only when the SQL would not parse. Over-masks on purpose:
    an over-masked cell costs one answer, a leaked value cannot be recalled.
    """
    g = build_governance(EKYC_ROWS)
    rows, masked = mask_rows(["name"], [["Bangladesh"]], g)
    assert rows == [[MASK_PLACEHOLDER]] and masked == ["name"]


def test_mask_rows_does_not_mutate_the_input():
    """A caller holding the original list — a cache, a retry buffer — must be safe."""
    g = build_governance(EKYC_ROWS)
    original = [["Rahim"]]
    out, _ = mask_rows(["name"], original, g,
                       column_sources={"name": {"applicant"}})
    assert original == [["Rahim"]]
    assert out is not original


def test_mask_rows_preserves_shape_and_nulls():
    g = build_governance(EKYC_ROWS)
    rows, _ = mask_rows(
        ["name", "id"], [["Rahim", 1], [None, 2]], g,
        column_sources={"name": {"applicant"}},
    )
    assert rows == [[MASK_PLACEHOLDER, 1], [None, 2]]


def test_masking_is_case_insensitive():
    """Oracle folds unquoted identifiers, so the driver returns PYEMPNAM."""
    g = build_governance([_row("pyempmas", "pyempnam", pii=True)])
    rows, masked = mask_rows(["PYEMPNAM"], [["X"]], g,
                             column_sources={"pyempnam": {"PYEMPMAS"}})
    assert rows == [[MASK_PLACEHOLDER]] and masked == ["PYEMPNAM"]


def test_empty_governance_returns_the_same_object():
    g = build_governance([])
    rows = [["a"]]
    out, masked = mask_rows(["x"], rows, g)
    assert out is rows and masked == []


# ── Cache: the highest-severity wiring ───────────────────────────────────────

def test_cache_key_differs_by_clearance():
    """
    Without this, governance is bypassable by asking a question a cleared
    colleague already asked: their unmasked rows are served straight from the
    cache and never reach the executor that would have masked them.
    """
    from app.modules.nl_query.result_cache import make_key

    keys = {
        make_key(question="q", datasource_id="d", schema_name="s",
                 allowed_tables=None, context_version=1, clearance=cl)
        for cl in (Clearance.none(), Clearance(True, False),
                   Clearance(False, True), Clearance(True, True))
    }
    assert len(keys) == 4


def test_cache_key_defaults_to_the_strictest_caller():
    from app.modules.nl_query.result_cache import make_key

    kwargs = dict(question="q", datasource_id="d", schema_name="s",
                  allowed_tables=None, context_version=1)
    assert make_key(**kwargs) == make_key(**kwargs, clearance=Clearance.none())


def test_chat_pipeline_passes_clearance_into_the_cache_key():
    from app.modules.chat import service as chat_service

    src = _strip_comments(inspect.getsource(chat_service.run_message_pipeline))
    assert "clearance=clearance" in src


# ── Executor wiring ──────────────────────────────────────────────────────────

def test_restricted_check_still_fails_closed_on_an_unreadable_query():
    """
    find_restricted_columns raises on unparseable SQL, and the shared gate must
    turn that into a refusal. A previous version of the executor inverted
    exactly that contract with `except ValueError: refs = []`. The gate moved
    into column_governance.check_restricted_reference on 2026-11-02, used by
    syntax_validator, sql_executor and REST /execute.
    """
    from app.modules.nl_query import column_governance
    from app.modules.nl_query.agent.nodes import sql_executor, syntax_validator

    src = _strip_comments(inspect.getsource(column_governance.check_restricted_reference))
    assert "except ValueError" in src
    assert "refs = []" not in src
    for node in (sql_executor.sql_executor_node, syntax_validator.syntax_validator_node):
        assert "check_restricted_reference(" in inspect.getsource(node)


def test_executor_masks_with_ast_bindings():
    from app.modules.nl_query.agent.nodes import sql_executor

    src = _strip_comments(inspect.getsource(sql_executor.sql_executor_node))
    assert "map_output_columns(" in src
    assert "column_sources=" in src


def test_external_api_gets_no_clearance_explicitly():
    """
    An unattended integration with no human accountable at request time. Set
    explicitly rather than left to a default, so the decision is visible.
    """
    from app.modules.external_api import router as ext_router

    src = inspect.getsource(ext_router)
    assert "clearance=Clearance.none()" in src
