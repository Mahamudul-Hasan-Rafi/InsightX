"""The prompt-format probe must preserve the evidence it asks models to classify."""

import json

import yaml
from langchain_core.messages import AIMessage, HumanMessage

from app.modules.nl_query.intent.history import PreviousResultMeta, build_classifier_input
from eval.intent_prompt_ab import _structured_context, context_as, markdown_policy
from app.modules.nl_query.intent.prompts import LIGHTWEIGHT_SYSTEM_PROMPT


def test_context_formats_preserve_clipped_user_text_and_result_metadata():
    messages = [
        HumanMessage(content='Show employee <000041> & division "Sales"'),
        AIMessage(content="One employee found", additional_kwargs={
            "route": "sql_query", "has_result": True,
        }),
    ]
    kwargs = dict(
        question='What about <his> division & "branch"?',
        messages=messages,
        previous_result=PreviousResultMeta(True, 1, ("EMPLOYEE", "DIVISION")),
        glossary_terms=("active & resigned",),
        max_turns=3, user_chars=300, summary_chars=200,
    )
    expected = _structured_context(build_classifier_input(**kwargs))

    assert json.loads(context_as(**kwargs, output_format="json")) == expected
    assert yaml.safe_load(context_as(**kwargs, output_format="yaml")) == expected
    assert expected["conversation_history"][0]["user"] == messages[0].content
    assert expected["previous_result"]["columns"] == "EMPLOYEE, DIVISION"
    assert expected["current_turn"]["user"] == kwargs["question"]


def test_json_policy_keeps_field_value_boundaries():
    policy = markdown_policy(LIGHTWEIGHT_SYSTEM_PROMPT, context_format="json")

    assert "`previous_route=clarification_required`" in policy
    assert "`outcome=asked_the_user_a_question`" in policy
    assert "`previous_result.available` is true" in policy
    assert "`previous_route`clarification_required" not in policy
