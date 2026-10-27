"""Internal completion recovery uses full detail, without a real model call."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.modules.nl_query.agent.nodes import sql_generator as node
from app.modules.nl_query.hierarchical_retrieval import RetrievalOptions
from app.modules.nl_query.retrieval_errors import RetrievalIndexUnavailable


class CompletionModel:
    temperature = 0

    def __init__(self, *, empty):
        self.empty = empty
        self.stream_prompts, self.retry_prompts = [], []

    async def astream(self, messages):
        self.stream_prompts.append(messages[-1].content)
        yield SimpleNamespace(content="" if self.empty else "SELECT ID FROM S.T")

    async def ainvoke(self, messages):
        self.retry_prompts.append(messages[-1].content)
        return SimpleNamespace(content="SELECT ID FROM S.T")


@pytest.mark.asyncio
@pytest.mark.parametrize("selective,empty,fail_full,expected_modes", [
    (True, True, False, ["selective", "full"]),
    (True, False, False, ["selective"]),
    (False, True, False, [None]),
    (True, True, True, ["selective", "full"]),
])
async def test_empty_stream_escalates_only_selective_context_preserving_prompt_blocks(
        monkeypatch, selective, empty, fail_full, expected_modes):
    model = CompletionModel(empty=empty)
    monkeypatch.setattr(node, "get_chat", AsyncMock(return_value=model))
    monkeypatch.setattr(node, "resolve_model_name", AsyncMock(return_value="synthetic-sql-model"))
    few_shots = AsyncMock(return_value="REVIEWED EXAMPLE: SELECT ID FROM S.T")
    mistakes = AsyncMock(return_value="KNOWN MISTAKE: do not count the wrong key")
    grounding = AsyncMock(return_value="CURATED CODE GROUNDING")
    monkeypatch.setattr(node, "fetch_few_shot_examples", few_shots)
    monkeypatch.setattr(node, "fetch_known_mistakes", mistakes)
    monkeypatch.setattr(node.code_grounding, "grounding_for_question", grounding)
    monkeypatch.setattr(node.context_builder, "format_conversation_history", lambda messages: "TOPIC HISTORY")
    calls, arguments = [], []

    async def render(**kwargs):
        mode = kwargs.get("context_mode")
        calls.append(kwargs)
        if mode == "full" and fail_full:
            raise RetrievalIndexUnavailable("synthetic metadata outage")
        if kwargs.get("diagnostics") is not None:
            kwargs["diagnostics"].update(mode=mode, visible_column_count=2)
        detail = "FULL AUTHORIZED DETAIL" if mode == "full" else "INITIAL SCHEMA"
        paths = [{"from_table": "T", "from_column": "ID", "to_table": "U",
                  "to_column": "ID", "source": "manual", "id": "trusted-edge"}]
        return detail, paths

    def build(**kwargs):
        arguments.append(dict(kwargs))
        return "\n".join(["BASE: " + kwargs["schema_context"], kwargs["code_domain_context"], kwargs["resolved_terms_context"],
                          *[kwargs.get(k, "") for k in ("few_shot", "known_mistakes", "grounding", "glossary", "retry_blocks")]])

    monkeypatch.setattr(node.context_builder, "build_schema_context", render)
    monkeypatch.setattr(node.context_builder, "build_sql_prompt", build)
    state = {
        "datasource_id": "11111111-1111-1111-1111-111111111111",
        "schema_name": "S", "tenant_id": "synthetic-tenant", "question": "Show employees",
        "selected_tables": ["T"], "db_config": {"engine": "postgresql"},
        "retrieval_options": RetrievalOptions(selective_context=selective, graph_first=True).state(),
        "column_evidence": {"columns": []}, "trusted_join_paths": [{"id": "trusted-edge"}],
        "glossary_context": "ATTACHED GLOSSARY", "code_domain_context": "RESOLVED CODE DOMAIN",
        "resolved_terms_context": "RESOLVED BUSINESS TERM", "clearance": {},
    }
    output = await node.sql_generator_node(state, {"configurable": {"db": None}})
    assert [c.get("context_mode") for c in calls] == expected_modes
    if fail_full:
        assert output["generated_sql"] == "" and "unavailable" in output["error_message"]
        assert model.retry_prompts == []
        return
    assert output["generated_sql"] == "SELECT ID FROM S.T"
    frozen=output['generation_evidence']
    assert frozen['sources']['schema']['text']==output['schema_context']
    assert frozen['sources']['few_shot']['text']==few_shots.return_value
    assert frozen['sources']['known_mistakes']['text']==mistakes.return_value
    assert frozen['sources']['grounding']['text']==grounding.return_value
    assert len(model.retry_prompts) == int(empty)
    for prompt in model.stream_prompts + model.retry_prompts:
        for block in ("REVIEWED EXAMPLE", "KNOWN MISTAKE", "CURATED CODE GROUNDING",
                      "ATTACHED GLOSSARY", "RESOLVED CODE DOMAIN", "RESOLVED BUSINESS TERM"):
            assert prompt.count(block) == 1
    few_shots.assert_awaited_once()
    mistakes.assert_awaited_once()
    grounding.assert_awaited_once()
    node.get_chat.assert_awaited_once()
    if selective and empty:
        assert "FULL AUTHORIZED DETAIL" in model.retry_prompts[0]
        assert "INITIAL SCHEMA" not in model.retry_prompts[0]
        assert output["schema_context"] == "FULL AUTHORIZED DETAIL"
        assert output["context_metrics"]["mode"] == "full"
        assert output["context_metrics"]["detail_escalation_reason"] == "empty_stream"
        assert calls[-1]["question"] is None
        assert calls[-1]["clearance"] == calls[0]["clearance"]
        assert calls[-1]["trusted_join_paths"] == state["trusted_join_paths"]
        assert arguments[-1]["conversation_history"] == arguments[0]["conversation_history"]
        assert arguments[-1]["sql_model"] == arguments[0]["sql_model"]
