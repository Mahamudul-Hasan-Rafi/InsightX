"""Bridge authority, visibility and context-budget contracts without live DB."""
import asyncio
import uuid

import pytest

from app.core.clearance import Clearance
from app.modules.nl_query import schema_graph as sg, trusted_graph as tg

DS = str(uuid.UUID(int=1))


def edge(a, b, identifier=None, **kwargs):
    return {"id":identifier or a+b,"from_table":a,"from_column":"ID",
            "to_table":b,"to_column":"ID","discovery_method":"manual",
            "join_condition":None, **kwargs}


def test_bfs_recovers_shortest_bridge_when_age_has_no_path():
    paths = tg.shortest_trusted_paths([edge("A","B"),edge("B","C"),
        edge("A","X"),edge("X","Y"),edge("Y","C")], ["A","C"], max_hops=3)
    assert paths[0]["tables"] == ["A","B","C"]
    assert paths[0]["hop_count"] == 2
    assert tg.shortest_trusted_paths([edge("A","B"),edge("B","C")], ["A","C"],max_hops=1)==[]


def test_direct_edge_wins_over_longer_bridge():
    paths=tg.shortest_trusted_paths([edge("A","B"),edge("B","C"),edge("A","C")],["A","C"])
    assert paths[0]["tables"]==["A","C"]


def test_rule_rechecks_extra_transformed_columns_and_schema():
    cols={"EMP":{"ID":{},"CODE":{}},"LOOKUP":{"ID":{},"PREFIX":{},"COMPANY":{}}}
    rule="LOOKUP.PREFIX || LOOKUP.ID = EMP.CODE AND LOOKUP.COMPANY = 'DV'"
    assert tg.join_condition_is_visible(rule,cols,schema_name="orbhrm",endpoints=("EMP","LOOKUP"))
    assert not tg.join_condition_is_visible(rule, {"EMP":{"ID":{},"CODE":{}},"LOOKUP":{"ID":{}}})
    assert not tg.join_condition_is_visible("OTHER.EMP.ID = LOOKUP.ID",cols,schema_name="orbhrm")
    assert not tg.join_condition_is_visible("EMP.ID=LOOKUP.ID; SELECT 1",cols)
    assert not tg.join_condition_is_visible("EMP.ID=LOOKUP.ID AND EXISTS(SELECT 1 FROM SECRET)",cols)


def test_rule_notes_are_preserved_but_cannot_name_hidden_columns():
    rule="EMP.ID=LOOKUP.ID\nNOTE: LOOKUP.COMPANY uses a different company code."
    cols={"EMP":{"ID":{}},"LOOKUP":{"ID":{},"COMPANY":{}}}
    assert tg.join_condition_is_visible(rule,cols)
    assert not tg.join_condition_is_visible(rule,{"EMP":{"ID":{}},"LOOKUP":{"ID":{}}},forbidden_columns={"COMPANY"})
    assert not tg.join_condition_is_visible("EMP.ID=LOOKUP.ID\nNOTE: COMPANY is hidden.",
        cols,forbidden_columns={"COMPANY"})
    assert tg.join_rule_column_pairs(rule)==[("EMP","ID"),("LOOKUP","ID"),("LOOKUP","COMPANY")]


def test_restricted_names_remain_table_qualified():
    # B.SECRET is hidden, but A.SECRET is authorized and must remain usable.
    assert tg.join_condition_is_visible("A.SECRET=B.ID",{"A":{"SECRET"},"B":{"ID"}},
                                        forbidden_columns={"SECRET"})


def test_unqualified_ambiguous_join_condition_is_rejected():
    assert not tg.join_condition_is_visible("ID = ID",{"A":{"ID"},"B":{"ID"}},endpoints=("A","B"))
    assert tg.join_condition_is_visible("A.ID=B.KEY",{"A":{"ID"},"B":{"KEY"}})


def test_age_scope_query_and_intermediate_nodes_are_checked():
    query=sg._path_query(DS,"A","C",2,tenant_id="tenant",schema_name="orbhrm")
    assert "a.tenant_id = 'tenant'" in query and "b.schema_name = 'orbhrm'" in query
    good='[{"properties":{"datasource_id":"'+DS+'","tenant_id":"tenant","schema_name":"orbhrm"}}::vertex]'
    assert sg._path_nodes_in_scope(good,DS,tenant_id="tenant",schema_name="orbhrm")
    wrong=good.replace('"orbhrm"','"ORBHRM"')
    assert not sg._path_nodes_in_scope(wrong,DS,tenant_id="tenant",schema_name="orbhrm")
    assert "$cypher$" not in sg._scope_literal("x'$cypher$")


@pytest.mark.asyncio
async def test_expansion_admits_complete_components_and_rejects_overflow(monkeypatch):
    async def visibility(*a,**kw):
        return {t:{"ID":{}} for t in "ABCXYZ"},{}
    async def relationships(*a,**kw):
        return [edge("A","B"),edge("B","C")]
    monkeypatch.setattr(tg,"load_column_visibility",visibility)
    monkeypatch.setattr(tg,"load_trusted_relationships",relationships)
    monkeypatch.setattr(sg,"find_join_paths_sync",lambda *a,**kw:[edge("A","SECRET")])
    result=await tg.expand_candidates(DS,"orbhrm","tenant",None,semantic_candidates=["A","C"],top_k=3)
    assert result["candidate_tables"]==["A","C","B"]
    assert set(result["protected_tables"])=={"A","B","C"}
    assert [e["id"] for e in result["join_paths"]]==["AB","BC"]
    assert result["diagnostics"]["age_rejected_edges"]==1
    rejected=await tg.expand_candidates(DS,"orbhrm","tenant",None,semantic_candidates=["A","C"],top_k=2)
    assert rejected["candidate_tables"]==["A","C"]
    assert not rejected["protected_tables"]
    assert rejected["diagnostics"]["rejected_components"][0]["reason"]=="protected_context_ceiling"


@pytest.mark.asyncio
async def test_expansion_rejects_impossible_exact_protection(monkeypatch):
    async def visibility(*a,**kw): return {t:{"ID":{}} for t in "ABC"},{}
    monkeypatch.setattr(tg,"load_column_visibility",visibility)
    with pytest.raises(ValueError,match="protected exact"):
        await tg.expand_candidates(DS,"orbhrm","tenant",None,semantic_candidates=["A","B","C"],
                                   protected_tables={"A","B","C"},top_k=2)


@pytest.mark.asyncio
async def test_extra_join_rule_tables_receive_structural_context(monkeypatch):
    async def visibility(*a,**kw): return {t:{"ID":{}} for t in "ABC"},{}
    async def relationships(*a,**kw):return [edge("A","B",required_tables=["A","B","C"])]
    monkeypatch.setattr(tg,"load_column_visibility",visibility)
    monkeypatch.setattr(tg,"load_trusted_relationships",relationships)
    monkeypatch.setattr(sg,"find_join_paths_sync",lambda *a,**kw:[])
    result=await tg.expand_candidates(DS,"orbhrm","tenant",None,semantic_candidates=["A","B"],top_k=3)
    assert set(result["candidate_tables"])=={"A","B","C"}
    assert set(result["protected_tables"])=={"A","B","C"}
    assert result["join_paths"][0]["path_tables"]==["A","B","C"]


class Rows:
    def __init__(self,rows): self.rows=rows
    def mappings(self): return self
    def all(self): return self.rows


class MetadataDB:
    def __init__(self): self.queries=[]
    async def execute(self,statement,params):
        self.queries.append((str(statement),params))
        if "FROM column_annotations" in str(statement):
            rows=[{"table_name":t,"column_name":c,"data_type":typ,"sensitivity_tag":tag}
                for t,c,typ,tag in [("A","ID","NUMBER",None),("B","ID","NUMBER",None),
                    ("B","SECRET","NUMBER","restricted"),("B","PAYLOAD","BLOB",None)]]
            return Rows([r for r in rows if "allowed" not in params or r["table_name"] in params["allowed"]])
        rows=[edge("A","B","valid"),edge("A","B","hidden",to_column="SECRET"),
              edge("A","B","bad-rule",join_condition="A.ID=B.ID AND B.SECRET='x'")]
        return Rows([r for r in rows if "allowed" not in params or
                     r["from_table"] in params["allowed"] and r["to_table"] in params["allowed"]])


@pytest.mark.asyncio
async def test_loader_rechecks_current_governance_and_scopes_before_using_edges():
    db=MetadataDB()
    edges=await tg.load_trusted_relationships(DS,"orbhrm","tenant",db,allowed_tables={"A","B"})
    assert [e["id"] for e in edges]==["valid"]
    assert all(params["tenant"]=="tenant" and params["schema"]=="orbhrm" for _,params in db.queries)
    assert "r.from_table=ANY(:allowed) AND r.to_table=ANY(:allowed)" in db.queries[-1][0]
    assert tuple(db.queries[-1][1]["methods"])==tg.TRUSTED_METHODS
    assert not await tg.load_trusted_relationships(DS,"orbhrm","tenant",db,allowed_tables={"A"})
    visible,_=await tg.load_column_visibility(DS,"orbhrm","tenant",db,clearance=Clearance(restricted=True))
    assert "SECRET" in visible["B"] and "PAYLOAD" not in visible["B"]
