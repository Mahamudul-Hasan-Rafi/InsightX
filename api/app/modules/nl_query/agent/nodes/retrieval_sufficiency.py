"""One concrete schema-retrieval retry before SQL, with existing clarification.

Similarity and model confidence are intentionally absent. Only already scoped
physical requirements can trigger retrieval again; lexical/embedding outages
are not semantic ambiguity. The node never writes SQL or another conversation
state machine, and returns ordinary state patches for the existing graph.
"""
from __future__ import annotations

from sqlalchemy import text

from app.core.clearance import Clearance
from app.modules.nl_query.hierarchical_retrieval import RetrievalOptions
from app.modules.nl_query.intent.history import awaiting_clarification
from app.modules.nl_query.trusted_graph import join_rule_column_pairs, load_column_visibility
from app.modules.nl_query.retrieval_errors import metadata_savepoint


def _fold(value):
    return " ".join(str(value or "").split()).casefold()


def _required_objects(state):
    """Gather factual requirements; generated/unresolved claims aren't pins."""
    required = []
    for field, reason in (("exact_tables","exact_table_missing"),
                          ("protected_tables","protected_table_missing")):
        required += [{"table":t,"reason":reason} for t in state.get(field) or []]
    required += [{"table":c["table"],"column":c["column"],"reason":"exact_column_missing"}
                 for c in state.get("exact_columns") or []]
    for binding in (state.get("grounded_semantic_contract") or {}).get("bindings") or []:
        if binding.get("validated") and binding.get("table"):
            required.append({"table":binding["table"],"column":binding.get("column"),
                             "reason":"required_lookup_missing" if binding.get("kind")=="lookup"
                                      else "resolved_object_missing"})
    for record in state.get("code_domain_hits") or []:
        if record.get("table") and record.get("domain_id"):
            required.append({"table":record["table"],"column":record.get("code_column"),
                             "reason":"required_lookup_missing"})
            if record.get("discriminator"):
                required.append({"table":record["table"],"column":record["discriminator"],
                                 "reason":"required_lookup_missing"})
    for record in state.get("resolved_terms") or []:
        if record.get("table") and record.get("codes"):
            for column in (record.get("code_column"),record.get("discriminator")):
                required.append({"table":record["table"],"column":column,
                                 "reason":"required_lookup_missing"})
    graph = state.get("graph_diagnostics") or {}
    components = graph.get("admitted_components") or [] if isinstance(graph,dict) else []
    required_ids = {str(identifier) for component in components
                    for identifier in component.get("relationship_ids") or []}
    selected={_fold(t) for t in state.get("selected_tables") or []}
    for component in components:
        required += [{"table":t,"reason":"bridge_context_missing"}
                     for t in component.get("tables") or []]
    for edge in state.get("trusted_join_paths") or []:
        if (str(edge.get("id")) in required_ids or
                {_fold(edge.get("from_table")),_fold(edge.get("to_table"))} <= selected):
            for prefix in ("from","to"):
                required.append({"table":edge.get(prefix+"_table"),
                    "column":edge.get(prefix+"_column"),"reason":"bridge_context_missing"})
            required += [{"table":table,"column":column,"reason":"bridge_context_missing"}
                         for table,column in join_rule_column_pairs(edge.get("join_condition"))]
    # A retry must not forget the concrete requirements that caused it merely
    # because another ranking no longer surfaces them. No new votes are added.
    if state.get("retrieval_retry_count"):
        required += (state.get("retrieval_sufficiency") or {}).get("required_objects") or []
    out,seen = [],set()
    for item in required:
        key=(_fold(item.get("table")),_fold(item.get("column")))
        if key[0] and key not in seen:
            seen.add(key);out.append(item)
    return out


def concrete_missing(state, required, visible=None):
    """Missing selected objects and confirmed current source/context gaps."""
    selected={_fold(t) for t in state.get("selected_tables") or []}
    current={_fold(t):{_fold(c) for c in cols} for t,cols in (visible or {}).items()}
    misses=[]
    for item in required:
        table,column=_fold(item.get("table")),_fold(item.get("column"))
        if visible is not None and (table not in current or column and column not in current[table]):
            misses.append({**item,"reason":"required_source_unavailable"})
        elif table not in selected:
            misses.append(dict(item))
    return misses


async def _genuine_ambiguity(state,db,visible):
    """Confirm different permitted business identities before asking anything.

    Repeated keys/descriptions across replicated tables are not automatically
    different meanings. Only distinct curated descriptions/units/temporal roles
    inside the current selected pool qualify, and an exact parent pin resolves
    the choice. This conservative gate cannot turn poor retrieval into a vague
    request to the user.
    """
    unresolved=(state.get("grounded_semantic_contract") or {}).get("unresolved") or []
    claims=[claim for claim in unresolved if claim.get("reason")=="ambiguous_identity"]
    if not claims:
        return None
    from app.modules.nl_query.retrieval_semantics import _identities, _phrase_in
    question=state.get("question") or ""
    selected={_fold(t) for t in state.get("selected_tables") or []}
    exact={_fold(t) for t in state.get("exact_tables") or []}
    rows=(await db.execute(text("""
        SELECT schema_name,table_name,column_name,business_description,synonyms,unit,temporal_role
        FROM column_annotations WHERE datasource_id=CAST(:ds AS uuid)
          AND tenant_id=:tenant AND schema_name=:schema AND NOT coalesce(is_stale,false)
          AND table_name=ANY(:tables)
        ORDER BY table_name,column_name
    """),{"ds":state["datasource_id"],"tenant":state["tenant_id"],"schema":state["schema_name"],
           "tables":sorted(t for t in visible if _fold(t) in selected)})).mappings().all()
    for claim in claims:
        target,quote=claim.get("target"),claim.get("source_quote")
        if not _phrase_in(quote,question) or not _phrase_in(target,quote):
            continue
        matches=[dict(row) for row in rows if row["column_name"] in visible.get(row["table_name"],{})
                 and _fold(target) in _identities(row)]
        if len(matches)<2 or sum(_fold(r["table_name"]) in exact for r in matches)==1:
            continue
        meanings={(_fold(r.get("business_description")),_fold(r.get("unit")),
                   _fold(r.get("temporal_role"))) for r in matches}
        if len(meanings)<2:
            continue
        choices=list(dict.fromkeys(f"{r['table_name']}.{r['column_name']}" for r in matches))[:3]
        prompt=f"Which {target} do you mean: {' or '.join(choices)}?"
        if len(prompt)>300:
            prompt="Which measure or dimension do you mean? Please specify its table and column."
        return {"question":prompt,"reason":"ambiguous_identity","candidate_count":len(matches)}
    return None


async def retrieval_sufficiency_node(state,config):
    """Ready, one retrieval retry, existing clarification, or explicit failure."""
    options=RetrievalOptions.resolve(state.get("retrieval_options"))
    if not options.sufficiency:
        return {"retrieval_sufficiency":{"status":"disabled","reasons":[]}}
    # Existing operational failures have priority over semantic interpretation.
    if state.get("error_message") or state.get("retrieval_status") in {
            "no_permitted_metadata","protected_overflow","index_unavailable","authorization_failed"}:
        return {"retrieval_sufficiency":{"status":"failed","reasons":[{"reason":"operational_failure"}]}}
    if not state.get("selected_tables"):
        return {"retrieval_sufficiency":{"status":"failed","reasons":[{"reason":"no_permitted_schema"}]},
                "error_message":"No permitted schema metadata is available for this request."}
    required=_required_objects(state)
    ambiguous=any(c.get("reason")=="ambiguous_identity" for c in
                  (state.get("grounded_semantic_contract") or {}).get("unresolved") or [])
    visible=None
    try:
        if required or ambiguous:
            db=config["configurable"]["db"]
            raw_allowed=state.get("allowed_tables")
            allowed=set(raw_allowed) if raw_allowed is not None else None
            async with metadata_savepoint(db):
                visible,_=await load_column_visibility(state["datasource_id"],state["schema_name"],
                    state["tenant_id"],db,allowed_tables=allowed,clearance=Clearance.from_state(state))
        misses=concrete_missing(state,required,visible)
        if misses:
            if any(m["reason"]=="required_source_unavailable" for m in misses):
                return {"retrieval_sufficiency":{"status":"failed","reasons":misses,
                            "required_objects":required},
                        "error_message":"Required schema metadata is unavailable for this request."}
            if int(state.get("retrieval_retry_count") or 0)<1:
                return {"retrieval_retry_count":1,"error_message":"",
                        "retrieval_sufficiency":{"status":"retry","reasons":misses,
                            "required_objects":required}}
            return {"retrieval_sufficiency":{"status":"failed","reasons":misses,
                        "required_objects":required},
                    "error_message":"The required schema could not be retrieved after one retry. Narrow the request or review the schema metadata."}
        if ambiguous:
            async with metadata_savepoint(db):
                ambiguity=await _genuine_ambiguity(state,db,visible)
            if ambiguity:
                if awaiting_clarification(state.get("messages") or []):
                    return {"retrieval_sufficiency":{"status":"failed","reasons":[{
                                "reason":"pending_clarification_not_repeated"}]},
                            "error_message":"That answer did not resolve the pending schema choice. Specify the intended table and column."}
                from app.modules.nl_query.agent.nodes.export_detector import _clarify
                return {**_clarify("ambiguous",ambiguity["question"]),
                        "retrieval_sufficiency":{"status":"clarify","reasons":[{
                            "reason":"ambiguous_identity","candidate_count":ambiguity["candidate_count"]}]}}
    except Exception as exc:
        # Metadata/authorization outages are operational. Never ask the user to
        # clarify a question merely because the schema service failed.
        return {"retrieval_sufficiency":{"status":"failed","reasons":[{
                    "reason":"metadata_unavailable","error":type(exc).__name__}]},
                "error_message":"Schema metadata could not be verified. Try again when the datasource is available."}
    return {"retrieval_sufficiency":{"status":"ready","reasons":[],"required_objects":required}}
