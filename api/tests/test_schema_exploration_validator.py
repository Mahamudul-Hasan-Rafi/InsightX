"""
tests/test_schema_exploration_validator.py
───────────────────────────────────────────
Grounding: anything the model names that is not in the accessible metadata
is removed; is_pii and every physical fact come from the stored annotation;
sample values the model invents are stripped; the response carries no field
outside the allowlist.
"""
from __future__ import annotations

import asyncio

from app.modules.nl_query.schema_exploration import context_builder, graph, validator
from app.modules.nl_query.schema_exploration.schemas import (
    ColumnOut,
    JoinPathOut,
    LLMColumn,
    LLMJoinPath,
    LLMOutput,
    LLMRelationship,
    LLMTable,
    RelationshipOut,
    SchemaExplorationResponse,
    TableOut,
)

from schema_exploration_fakes import DS_ID, SCHEMA, TENANT, FakeDB, good_reply, scope_for, user_with


def _catalog_and_edges(user):
    scope = scope_for(user)
    db = FakeDB()
    known = asyncio.run(context_builder.list_known_tables(
        datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT, scope=scope, db=db))
    catalog = asyncio.run(context_builder.load_catalog(
        known, datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT, scope=scope, db=db))
    edges = asyncio.run(graph.load_edges(
        datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT, scope=scope, known_tables=known, db=db))
    return scope, catalog, edges, known


def _ground(output, user=None, shown=None, **kw):
    scope, catalog, edges, known = _catalog_and_edges(user or user_with(admin=True))
    return validator.ground(
        output, question="q", catalog=catalog, shown_tables=shown or known, edges=edges, scope=scope,
        computed_paths=kw.pop("computed_paths", []), candidate_tables=known, live_data_note=None, **kw,
    )


def test_hallucinated_table_column_and_sample_values_are_removed():
    out = LLMOutput.model_validate(good_reply(tables=[
        {"table_name": "GHOST_TABLE", "purpose": "x", "relevance": "primary", "columns": []},
        {"table_name": "BRANCH", "purpose": "branch master", "relevance": "primary", "columns": [
            {"column_name": "BR_CD", "why_relevant": "key", "sample_values": ["001", "002"]},
            {"column_name": "NO_SUCH_COLUMN", "why_relevant": "made up"},
        ]},
    ]))
    resp = _ground(out)
    names = [t.table_name for t in resp.tables]
    assert names == ["BRANCH"]
    cols = resp.tables[0].columns
    assert [c.column_name for c in cols] == ["BR_CD"]
    assert cols[0].sample_values == []
    assert resp.stats["dropped_tables"] == 1
    assert resp.stats["dropped_columns"] == 1
    assert resp.stats["dropped_sample_values"] == 2
    assert any("removed" in c for c in resp.caveats)
    assert resp.confidence == "medium"          # high was downgraded because items were dropped


def test_is_pii_is_overwritten_by_the_stored_flag_in_both_directions():
    out = LLMOutput.model_validate(good_reply(tables=[
        {"table_name": "CUSTOMER", "purpose": "kyc", "relevance": "primary", "columns": [
            {"column_name": "CUST_NAME", "why_relevant": "name", "is_pii": False},   # stored: True
            {"column_name": "CUST_ID", "why_relevant": "id", "is_pii": True},        # stored: False
            {"column_name": "PHONE", "why_relevant": "phone"},                       # omitted -> stored True
        ]},
    ], relationships=[], join_paths=[]))
    resp = _ground(out)
    by = {c.column_name: c for c in resp.tables[0].columns}
    assert by["CUST_NAME"].is_pii is True
    assert by["CUST_ID"].is_pii is False
    assert by["PHONE"].is_pii is True
    assert resp.tables[0].pii_column_count == 2
    assert resp.stats["pii_overwrites"] == 2
    # Physical facts come from metadata too.
    assert by["CUST_ID"].is_primary_key and by["CUST_ID"].nullable is False
    assert by["CUST_NAME"].sensitivity_tag == "confidential"


def test_relationships_and_paths_must_match_loaded_edges():
    out = LLMOutput.model_validate(good_reply(
        relationships=[
            {"from_table": "ACCOUNTS", "from_column": "BR_CD", "to_table": "BRANCH", "to_column": "BR_CD", "explanation": "ok"},
            {"from_table": "BRANCH", "from_column": "BR_CD", "to_table": "ACCOUNTS", "to_column": "BR_CD", "explanation": "reversed duplicate"},
            {"from_table": "BRANCH", "from_column": "BR_NAME", "to_table": "REGION", "to_column": "REGION_NAME", "explanation": "invented"},
        ],
        join_paths=[
            {"description": "ok", "path": ["ACCOUNTS", "BRANCH", "REGION"]},
            {"description": "bad hop", "path": ["ACCOUNTS", "REGION"]},
            {"description": "ghost", "path": ["ACCOUNTS", "GHOST"]},
        ],
    ))
    resp = _ground(out)
    rel_keys = {(r.from_table, r.from_column, r.to_table, r.to_column) for r in resp.relationships}
    assert ("ACCOUNTS", "BR_CD", "BRANCH", "BR_CD") in rel_keys
    assert not any(r.from_column == "BR_NAME" for r in resp.relationships)
    assert resp.stats["dropped_relationships"] == 2        # reversed duplicate + invented
    assert [p.path for p in resp.join_paths] == [["ACCOUNTS", "BRANCH", "REGION"]]
    assert resp.stats["dropped_join_paths"] == 2
    # The hops of a kept path are listed as relationships, with their stored source.
    inferred = [r for r in resp.relationships if r.from_table == "BRANCH" and r.to_table == "REGION"]
    assert inferred and inferred[0].source == "inferred" and inferred[0].relationship_type == "many-to-one"
    assert any("inferred" in c for c in resp.caveats)


def _reply_with_customer_and_region():
    tables = good_reply()["tables"] + [
        {"table_name": "CUSTOMER", "purpose": "holder", "relevance": "supporting", "columns": []},
        {"table_name": "REGION", "purpose": "region", "relevance": "supporting", "columns": []},
    ]
    return LLMOutput.model_validate(good_reply(tables=tables))


def test_computed_paths_are_added_deduplicated_and_carry_their_join_conditions():
    resp = _ground(_reply_with_customer_and_region(), computed_paths=[
        ["BRANCH", "ACCOUNTS"],                         # reverse of the model's path: same join
        ["CUSTOMER", "ACCOUNTS", "BRANCH", "REGION"],
    ])
    paths = [p.path for p in resp.join_paths]
    assert paths.count(["ACCOUNTS", "BRANCH"]) == 1 and ["BRANCH", "ACCOUNTS"] not in paths
    long = next(p for p in resp.join_paths if p.path[0] == "CUSTOMER")
    assert long.path == ["CUSTOMER", "ACCOUNTS", "BRANCH", "REGION"]
    # The technical half lives in `via`, one condition per hop, from table_relationships.
    assert long.via == [
        "ACCOUNTS.CUST_ID = CUSTOMER.CUST_ID",
        "ACCOUNTS.BR_CD = BRANCH.BR_CD",
        "BRANCH.REGION_CD = REGION.REGION_CD",
    ]
    # The description is plain language built from the STORED table descriptions.
    assert long.description == (
        "Customer master together with geographic regions grouping branches, linked through ACCOUNTS, BRANCH"
    )
    assert "=" not in long.description


def _catalog_of(**descriptions):
    from app.modules.nl_query.schema_exploration.context_builder import Catalog, TableMeta
    cat = Catalog()
    for name, desc in descriptions.items():
        cat.tables[name.upper()] = TableMeta(name=name.upper(), schema_name="S", description=desc)
    return cat


def test_path_summary_strips_verb_lead_ins_and_keeps_title_case_names():
    # Measured on ORBHRM before the fix: "... together with defines and manages
    # employee absence approval applications" and "... with employee Payroll
    # Attendance Log".
    cat = _catalog_of(
        a="Employee Leave Balance Calculation / Accrual",
        b="Defines and manages employee absence approval applications. Each row is one request.",
        c="Employee Payroll Attendance Log",
        d="This table stores customer deposit accounts (one row per account)",
        e=None,
    )
    assert validator.path_summary(["A", "B"], cat) == (
        "Employee Leave Balance Calculation / Accrual together with employee absence approval applications"
    )
    assert validator.path_summary(["A", "C"], cat) == (
        "Employee Leave Balance Calculation / Accrual together with Employee Payroll Attendance Log"
    )
    # Lead-in stripped at the START too, and the clause re-capitalised; a
    # table with no description falls back to its name, untouched.
    assert validator.path_summary(["D", "E"], cat) == "Customer deposit accounts together with E"
    assert validator.path_summary(["D", "A", "E"], cat).endswith(", linked through A")
    assert validator.path_summary(["D", "GHOST"], cat) == ""


def test_model_description_wins_and_is_clipped():
    reply = good_reply(join_paths=[{"description": "each account with its owning branch " * 20,
                                    "path": ["ACCOUNTS", "BRANCH"]}])
    resp = _ground(LLMOutput.model_validate(reply))
    p = resp.join_paths[0]
    assert p.description.startswith("each account with its owning branch")
    assert len(p.description) <= 200
    assert p.via == ["ACCOUNTS.BR_CD = BRANCH.BR_CD"]


def test_computed_path_between_tables_outside_the_answer_is_not_added():
    # The answer is BRANCH + ACCOUNTS; a path ending in REGION explains a join
    # the answer never talks about, so it stays out.
    resp = _ground(LLMOutput.model_validate(good_reply(join_paths=[])),
                   computed_paths=[["ACCOUNTS", "BRANCH", "REGION"], ["ACCOUNTS", "BRANCH"]])
    assert [p.path for p in resp.join_paths] == [["ACCOUNTS", "BRANCH"]]
    assert resp.join_paths[0].description == "Customer deposit and loan accounts together with bank branches"


def test_join_paths_are_capped():
    from app.modules.nl_query.schema_exploration.validator import MAX_JOIN_PATHS
    many = [["ACCOUNTS", "BRANCH"]] * 3 + [["CUSTOMER", "ACCOUNTS"], ["ACCOUNTS", "BRANCH", "REGION"],
                                          ["CUSTOMER", "ACCOUNTS", "BRANCH"], ["CUSTOMER", "ACCOUNTS", "BRANCH", "REGION"],
                                          ["BRANCH", "REGION"]]
    resp = _ground(_reply_with_customer_and_region(), computed_paths=many)
    assert len(resp.join_paths) <= MAX_JOIN_PATHS
    assert len({tuple(p.path) for p in resp.join_paths}) == len(resp.join_paths)


def test_nothing_survives_gives_honest_answer_with_candidates():
    out = LLMOutput.model_validate(good_reply(tables=[{"table_name": "GHOST", "purpose": "", "relevance": "primary", "columns": []}]))
    resp = _ground(out)
    assert resp.tables == [] and resp.relationships == [] and resp.join_paths == []
    assert resp.confidence == "low"
    assert "couldn't find a confident match" in resp.summary
    assert "BRANCH" in resp.candidate_tables
    # None at all (model unavailable) behaves the same.
    resp = _ground(None)
    assert resp.tables == [] and resp.candidate_tables


def test_model_may_say_nothing_matched_in_its_own_words():
    out = LLMOutput.model_validate(good_reply(summary="No table here stores vehicle data.", tables=[], relationships=[], join_paths=[]))
    resp = _ground(out)
    assert resp.summary == "No table here stores vehicle data." and resp.confidence == "low"


def test_budget_trimmed_table_named_via_a_relationship_is_still_grounded():
    # ACCOUNTS was loaded into the catalog but not rendered as a block (budget);
    # the model learned its name from BRANCH's relationship line. Keeping it is
    # grounded because every detail comes from the catalog, not the model.
    out = LLMOutput.model_validate(good_reply())
    resp = _ground(out, shown=["BRANCH"])
    assert [t.table_name for t in resp.tables] == ["BRANCH", "ACCOUNTS"]
    assert resp.tables[1].columns[0].data_type == "VARCHAR2(5)"      # from metadata
    assert resp.stats["dropped_tables"] == 0
    assert resp.stats["retrieved_tables"] == 1


def test_response_fields_are_exactly_the_allowlist():
    resp = _ground(LLMOutput.model_validate(good_reply()))
    dumped = resp.model_dump()
    assert set(dumped) == {
        "mode", "question", "summary", "tables", "relationships", "join_paths",
        "confidence", "caveats", "live_data_note", "candidate_tables", "stats",
    }
    assert set(dumped["tables"][0]) == {
        "table_name", "schema_name", "purpose", "relevance", "columns", "pii_column_count",
        "synonyms", "grain", "role", "data_quality",
    }
    assert set(dumped["tables"][0]["columns"][0]) == {
        "column_name", "data_type", "is_primary_key", "is_foreign_key", "nullable", "description",
        "is_pii", "sensitivity_tag", "sample_values", "why_relevant", "synonyms", "unit", "data_quality",
    }
    assert set(dumped["relationships"][0]) == {
        "from_table", "from_column", "to_table", "to_column", "relationship_type", "source", "explanation",
    }
    assert set(dumped["join_paths"][0]) == {"description", "path", "via", "alternatives"}
    # The strict models refuse anything extra, so a stray ORM field can never leak.
    for model in (SchemaExplorationResponse, TableOut, ColumnOut, RelationshipOut, JoinPathOut):
        assert model.model_config.get("extra") == "forbid"


def test_deterministic_output_is_grounded_like_any_other():
    scope, catalog, edges, known = _catalog_and_edges(user_with(admin=True))
    out = validator.deterministic_output(
        catalog=catalog, ordered_tables=["BRANCH", "ACCOUNTS", "GHOST"],
        column_hits={"BRANCH": ["BR_CD"]}, edges=edges,
    )
    assert [t.table_name for t in out.tables] == ["BRANCH", "ACCOUNTS"]
    resp = validator.ground(out, question="q", catalog=catalog, shown_tables=known, edges=edges, scope=scope,
                            computed_paths=[], candidate_tables=known, live_data_note=None)
    assert resp.confidence == "low" and resp.tables and resp.relationships
    assert resp.tables[0].columns[0].column_name == "BR_CD"      # matched column first


# ── Model prose is grounded too ──────────────────────────────────────────────

def _restricted_user():
    return user_with(tables=["BRANCH", "ACCOUNTS", "CUSTOMER", "REGION"])


def _with_summary(summary, **kw):
    return LLMOutput.model_validate(good_reply(summary=summary, **kw))


def test_a_sentence_naming_an_ungranted_table_is_removed_from_the_summary():
    """The review's scenario: a steward note names it, and the model repeats it."""
    resp = _ground(_with_summary(
        "`BRANCH` holds branch offices. Executive pay is in `SALARY_SECRETS.AMOUNT`, see SALARY_SECRETS too."
    ), user=_restricted_user())
    assert resp.summary == "`BRANCH` holds branch offices."
    assert "SALARY_SECRETS" not in resp.summary
    assert resp.stats["dropped_prose_sentences"] == 1
    assert any("removed" in c for c in resp.caveats)
    assert resp.confidence == "medium"


def test_an_invented_table_is_removed_but_real_names_and_ordinary_prose_stay():
    resp = _ground(_with_summary(
        "`BRANCH` joins `ACCOUNTS` through `ACCOUNTS.BR_CD`. A NOTE for HR teams: use PII rules. "
        "History lives in BRANCH_ARCHIVE."
    ))
    assert "BRANCH_ARCHIVE" not in resp.summary
    assert "`ACCOUNTS.BR_CD`" in resp.summary and "HR teams" in resp.summary
    assert resp.stats["dropped_prose_sentences"] == 1


def test_a_column_is_checked_against_its_own_table():
    """Governance is table-qualified: BRANCH having BR_CD says nothing about REGION.BR_CD."""
    resp = _ground(_with_summary("`BRANCH.BR_CD` is the key. `REGION.BR_CD` is too."))
    assert resp.summary == "`BRANCH.BR_CD` is the key."


def test_a_restricted_column_hidden_from_the_caller_is_removed():
    resp = _ground(_with_summary("`CUSTOMER.CUST_ID` identifies them. `CUSTOMER.NID` is the national ID."),
                   user=_restricted_user())
    assert "NID" not in resp.summary


def test_every_model_written_field_is_checked():
    out = LLMOutput.model_validate(good_reply(
        summary="`BRANCH` holds branches.",
        tables=[{"table_name": "BRANCH", "purpose": "Mirrors SALARY_SECRETS.", "relevance": "primary", "columns": [
            {"column_name": "BR_CD", "why_relevant": "Links to SALARY_SECRETS."},
        ]}],
        relationships=[{"from_table": "ACCOUNTS", "from_column": "BR_CD", "to_table": "BRANCH", "to_column": "BR_CD",
                        "explanation": "Also see SALARY_SECRETS."}],
        join_paths=[{"description": "Reaches SALARY_SECRETS.", "path": ["ACCOUNTS", "BRANCH"]}],
        caveats=["SALARY_SECRETS is incomplete."],
    ))
    resp = _ground(out, user=_restricted_user())
    assert "SALARY_SECRETS" not in resp.model_dump_json()
    assert resp.stats["dropped_prose_sentences"] == 5
    # A card still needs a purpose and a path a description: both fall back to stored text.
    assert resp.tables[0].purpose == "Bank branches"
    assert resp.join_paths[0].description.startswith("Customer deposit and loan accounts")


def test_a_summary_with_nothing_left_falls_back_rather_than_going_blank():
    resp = _ground(_with_summary("Everything is in GHOST_TABLE."))
    assert resp.summary == "See the tables below."


def _guard(question="q", extended=None, description="Stored text"):
    from app.modules.nl_query.schema_exploration.context_builder import Catalog, TableMeta
    cat = Catalog()
    cat.tables["BRANCH"] = TableMeta("BRANCH", SCHEMA, description, extended=extended)
    return validator._ProseGuard(cat, [], question)


def test_a_name_the_user_typed_may_be_repeated():
    assert _guard("where is EMP_SALARY?").clean("There is no EMP_SALARY here.", 100) == "There is no EMP_SALARY here."


def test_a_guessed_name_known_only_from_a_note_is_not_confirmed():
    guard = _guard("where is EMP_SALARY?", extended="Pay moved to EMP_SALARY in 2024.")
    assert guard.clean("EMP_SALARY holds pay.", 100) == ""


def test_a_business_term_from_a_stored_description_is_not_treated_as_an_identifier():
    guard = _guard(description="Grades such as HIKMAH and STELAR")
    assert guard.clean("HIKMAH is a grade.", 100) == "HIKMAH is a grade."


def test_clipping_happens_after_the_check_so_it_cannot_invalidate_a_name():
    assert _guard().clean("BRANCH", 3) == "BRA"


# ── Table pairs with several relationships ───────────────────────────────────

def _codes_world():
    from app.modules.nl_query.schema_exploration.context_builder import Catalog, ColumnMeta, TableMeta

    def col(name):
        return ColumnMeta(name, None, None, False, False, None, False, None)

    cat = Catalog()
    cat.tables["EMP"] = TableMeta("EMP", SCHEMA, "Employees", [col("CATCD"), col("DIVCD"), col("GRDCD")])
    cat.tables["CODES"] = TableMeta("CODES", SCHEMA, "Code lookup", [col("CODE")])
    edges = [
        graph.Edge("EMP", c, "CODES", "CODE", "many-to-one", "declared", "fk_constraint", None)
        for c in ("CATCD", "DIVCD", "GRDCD")
    ]
    return cat, edges


def _codes_tables():
    return [{"table_name": "EMP", "purpose": "staff", "relevance": "primary", "columns": []},
            {"table_name": "CODES", "purpose": "codes", "relevance": "supporting", "columns": []}]


def _ground_codes(output=None, column_hits=None):
    cat, edges = _codes_world()
    out = output or LLMOutput.model_validate(good_reply(
        summary="See below.", tables=_codes_tables(), relationships=[], join_paths=[]))
    return validator.ground(
        out, question="q", catalog=cat, shown_tables=["EMP", "CODES"], edges=edges,
        scope=scope_for(user_with(admin=True)), computed_paths=[["EMP", "CODES"]],
        candidate_tables=["EMP", "CODES"], live_data_note=None, column_hits=column_hits,
    )


def test_a_question_matched_column_picks_the_join_and_the_rest_are_alternatives():
    """The review's scenario: a division question must not get the category join."""
    resp = _ground_codes(column_hits={"EMP": ["DIVCD"]})
    path = resp.join_paths[0]
    assert path.via == ["EMP.DIVCD = CODES.CODE"]
    assert path.alternatives == ["EMP.CATCD = CODES.CODE", "EMP.GRDCD = CODES.CODE"]
    assert not any("more than one way" in c for c in resp.caveats)


def test_the_relationship_the_model_named_wins():
    out = LLMOutput.model_validate(good_reply(
        summary="See below.", tables=_codes_tables(), join_paths=[],
        relationships=[{"from_table": "EMP", "from_column": "GRDCD", "to_table": "CODES", "to_column": "CODE",
                        "explanation": "grade label"}],
    ))
    resp = _ground_codes(out, column_hits={"EMP": ["DIVCD"]})
    assert resp.join_paths[0].via == ["EMP.GRDCD = CODES.CODE"]


def test_with_nothing_to_go_on_the_answer_says_the_choice_is_open():
    resp = _ground_codes()
    assert len(resp.join_paths[0].alternatives) == 2
    assert any("more than one way" in c for c in resp.caveats)


def test_every_relationship_of_a_hop_is_listed():
    resp = _ground_codes()
    assert {r.from_column for r in resp.relationships} == {"CATCD", "DIVCD", "GRDCD"}


def test_answers_saved_before_alternatives_existed_still_validate():
    assert JoinPathOut(description="x", path=["A", "B"], via=["A.X = B.X"]).alternatives == []
