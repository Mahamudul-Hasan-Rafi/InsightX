"""Execution-question invariants, deliberately separate from audit quality."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.core.config import settings
from app.modules.nl_query.agent.nodes import question_resolver as qr
from app.modules.nl_query.intent.rewrite_validation import validate_question
from app.modules.nl_query.intent.history import has_context_reference


def answer(question, **extra):
    return json.dumps({"status": "resolved", "question": question, "clarification_question": "", **extra})


def run(monkeypatch, current, earlier, replies):
    if isinstance(replies, str):
        replies = [replies]
    iterator = iter(replies)
    llm = SimpleNamespace(ainvoke=AsyncMock(side_effect=lambda _: SimpleNamespace(content=next(iterator))))
    monkeypatch.setattr(qr, "get_chat", AsyncMock(return_value=llm))
    state = {"question": current, "messages": [HumanMessage(content=earlier),
        AIMessage(content="Earlier result", additional_kwargs={"route": "sql_query", "relation": "new_topic"})],
        "relation": "follow_up", "route": "sql_query", "tenant_id": "test"}
    return asyncio.run(qr.question_resolver_node(state, {"configurable": {"db": None}})), llm


@pytest.mark.parametrize("current,earlier,rewrite,changes", [
    ("and in April?", "How many late arrivals were recorded in March 2023?",
     "How many late arrivals were recorded in April 2023?",
     [{"field": "period_month", "action": "set", "value": "April 2023", "source_quote": "April"}]),
    ("show the departments name also", "Show employees in the system design department",
     "Show employees in the system design department with the department name also.",
     [{"field": "grouping", "action": "set", "value": "department name", "source_quote": "departments name"}]),
    ("I meant 2022, not 2023", "Which employee had the most absences in 2023?",
     "Which employee had the most absences in 2022?", []),
    ("what about his division?", "Who is MD. NEZAMAL HOQUE?",
     "What is MD. NEZAMAL HOQUE's division?",
     [{"field": "entity", "action": "inherit", "value": "MD NEZAMAL HOQUE", "source_quote": "MD. NEZAMAL HOQUE"}]),
    ("show both months side by side", "Compare late arrivals in March 2023 and April 2023",
     "Show late arrivals in both March 2023 and April 2023 side by side.",
     [{"field": "period_month", "action": "inherit", "value": "March and April", "source_quote": "March 2023 and April 2023"}]),
])
def test_real_request_shapes_survive_audit_variation(monkeypatch, current, earlier, rewrite, changes):
    out, llm = run(monkeypatch, current, earlier, answer(rewrite, changes=changes))
    assert out["effective_question"] == rewrite and out["followup_resolved"]
    assert llm.ainvoke.await_count == 1


@pytest.mark.parametrize("audit", [None, "bad list", [{"field": "unknown"}], [{"field": "measure", "action": "inherit"}]])
def test_malformed_audit_is_recorded_without_rejecting_grounded_question(monkeypatch, audit):
    events = []
    monkeypatch.setattr(qr, "emit", lambda event, **data: events.append((event, data)))
    out, llm = run(monkeypatch, "and in April?", "Late arrivals in March 2023",
        answer("How many late arrivals were recorded in April 2023?", changes=audit))
    assert out["followup_resolved"] and llm.ainvoke.await_count == 1
    assert any(e == "model_validation" and d["audit_warnings"] for e, d in events)


def test_bad_legacy_quote_cannot_destroy_an_independently_grounded_name(monkeypatch):
    out, _ = run(monkeypatch, "his status?", "Who is Rafi?", answer("What is Rafi's status?",
        carried_context=[{"value": "Rafi", "source_quote": "invented quote"}]))
    assert out["followup_resolved"]


def test_contextual_noop_is_repaired_before_sql_generation(monkeypatch):
    fragment = "and in April?"
    complete = "How many late arrivals were recorded in April 2023?"
    out, llm = run(monkeypatch, fragment, "How many late arrivals were recorded in March 2023?",
                   [answer(fragment), answer(complete)])
    assert llm.ainvoke.await_count == 2
    assert out["followup_resolved"] and out["effective_question"] == complete
    assert out.get("relation", "follow_up") == "follow_up"


def test_contextual_noop_does_not_become_a_new_topic_after_failed_repair(monkeypatch):
    fragment = "and in April?"
    out, llm = run(monkeypatch, fragment, "How many late arrivals were recorded in March 2023?",
                   [answer(fragment), answer(fragment)])
    assert llm.ainvoke.await_count == 2
    assert out["route"] == "clarification_required"
    assert not out["followup_resolved"]


@pytest.mark.parametrize("fragment", ["and in April?", "which ones had more than 5?", "now by division"])
def test_reference_fragments_need_a_standalone_rewrite(fragment):
    assert has_context_reference(fragment)


def test_same_day_is_a_data_comparison_not_a_history_reference():
    assert not has_context_reference("How many employees were late and left early on the same day in 2023?")
    assert has_context_reference("Show the same count for 2022")


@pytest.mark.parametrize("question,source,current,error", [
    ("Show employee 999999's department", "Employee 000041", "his department?", "numeric"),
    ("Show employees with code CT999", "Category CT001", "show that category", "code"),
    ("What is Karim's division?", "Who is Rafi?", "his division?", "person"),
    ("Who is Sayeed Hoque?", "Who is Sayeed Anwar? MD Nezamal Hoque is another person.", "his name?", "person"),
    ("Show absences in 2023", "Absences in 2023", "I meant 2022, not 2023", "numeric"),
    ("Show late arrivals in April", "Late arrivals in March 2023", "and in April?", "year"),
    ("Show employee 000041's late arrivals in June 2023", "Employee 000041 late arrivals May 2023", "all employees in June", "entity"),
    ("Show employee 000041's status", "Employee 000041 is Rafi", "No, I meant Sayeed Anwar", "entity"),
    ("Show ST002 employees", "ST001 and ST002 are codes", "show ST001 employees", "code"),
    ("SELECT 1", "1 record", "show it", "invalid"),
    ("Show <script>people</script>", "people", "show them", "invalid"),
])
def test_independent_fact_guards_do_not_depend_on_audit(question, source, current, error):
    with pytest.raises(ValueError, match=error):
        validate_question(question, source, current)


# 2026-11-02: a capitalised verb opening the rewrite was glued onto the name
# ("Rank Ashiqur Rahman Ashik"), so a correct rewrite naming the previous
# turn's person was refused as an invented one. See _name_candidates.
@pytest.mark.parametrize("question,source,current", [
    ("Rank Ashiqur Rahman Ashik's late days count from February 2024 to December 2024 "
     "compared to all other employees.",
     "Tell me how many days Ashiqur Rahman Ashik was late from February 2024 to December 2024",
     "Can you rank his late days count compared to all other employees?"),
    ("Compare Karim Uddin's leave days with the team average.",
     "How many leave days did Karim Uddin take?", "Compare his leave days with the team average"),
    ("Show leave days by month. Plot Karim Uddin's trend.",
     "How many leave days did Karim Uddin take?", "plot his trend"),
])
def test_sentence_initial_verb_is_not_part_of_a_known_name(question, source, current):
    validate_question(question, source, current)


@pytest.mark.parametrize("question,source,current", [
    # The name itself is still not in the history.
    ("Rank Karim's late days compared to all other employees.", "Who is Rafi?", "rank his late days"),
    # An invented first name before a known surname is still refused.
    ("Rank Karim Rafi's late days compared to all other employees.", "Who is Rafi?", "rank his late days"),
    # Not at a sentence start: no word is dropped.
    ("Please rank Karim Rafi's late days.", "Who is Rafi?", "rank his late days"),
])
def test_dropping_a_sentence_initial_word_never_admits_an_invented_name(question, source, current):
    with pytest.raises(ValueError, match="person"):
        validate_question(question, source, current)


def test_hallucinated_removal_entry_cannot_authorize_dropping_current_year(monkeypatch):
    monkeypatch.setattr(settings, "question_rewrite_validation_enforced", True)  # opt-in since 2026-11-02
    payload = answer("Show Rafi's status", changes=[{"field": "period_year", "action": "remove",
        "previous_value": "2025", "source_quote": "October 2025"}])
    out, _ = run(monkeypatch, "October 2025", "Who is Rafi?", [payload, payload])
    assert out["route"] == "clarification_required"
    assert "October 2025" in out["clarification_question"]


@pytest.mark.parametrize("earlier,current,rewrite", [
    ("Late arrivals 2023", "I meant 2022, not 2023", "Show late arrivals in 2022"),
    ("Codes ST001 ST002", "ST002 instead of ST001", "Show ST002 employees"),
    ("employee 000041", "all employees except employee 000041", "Show all employees except employee 000041"),
    ("2023 arrivals", "Show all employees with their departments", "Show all employees with their departments"),
    ("departments", "show more than 5", "Show departments with count > 5"),
])
def test_valid_negation_population_and_comparison(earlier, current, rewrite):
    validate_question(rewrite, earlier, current)


def test_one_clarification_challenge_uses_original_context(monkeypatch):
    clarification = json.dumps({"status": "clarification_required", "question": "",
        "clarification_question": "Which divisions had more than 5 leave applications in April 2023?"})
    rewrite = "Which divisions had more than 5 leave applications in April 2023?"
    out, llm = run(monkeypatch, "which ones had more than 5?",
        "Show leave applications by division in April 2023", [clarification, answer(rewrite)])
    assert out["effective_question"] == rewrite and llm.ainvoke.await_count == 2
    assert "proposed_clarification" in llm.ainvoke.call_args.args[0][-1].content


def test_genuine_ambiguity_remains_a_question_after_one_challenge(monkeypatch):
    clarification = json.dumps({"status": "clarification_required", "question": "",
        "clarification_question": "Do you mean Rafi or Karim?"})
    out, llm = run(monkeypatch, "his division?", "Rafi and Karim are employees", [clarification, clarification])
    assert out["route"] == "clarification_required" and llm.ainvoke.await_count == 2


def test_provider_retries_share_overall_deadline(monkeypatch):
    monkeypatch.setattr(settings, "question_rewrite_timeout_seconds", .03)
    async def slow(*args, **kwargs):
        await asyncio.sleep(1)
    monkeypatch.setattr(qr, "invoke_model", slow)
    out, llm = run(monkeypatch, "his status?", "Who is Rafi?", answer("What is Rafi's status?"))
    assert out["route"] == "clarification_required" and not out["followup_resolved"]


def test_code_grounding_receives_only_the_resolved_followup(monkeypatch):
    from app.modules.code_domains import retrieval
    from app.modules.nl_query.agent.nodes import table_selector
    # The old code category must not reach the grounding step as a second
    # competing request when the user replaces it in a follow-up.
    out, _ = run(monkeypatch, "and casual leave instead?", "Count medical leave applications in May 2023",
        answer("Count casual leave applications in May 2023"))
    ground = AsyncMock(return_value=retrieval.GroundingResult())
    monkeypatch.setattr(retrieval, "ground_question", ground)
    state = {"question": "and casual leave instead?", "effective_question": out["effective_question"],
             "datasource_id": "test", "schema_name": "HR", "tenant_id": "test"}
    asyncio.run(table_selector._with_value_grounding(state, None, {"selected_tables": ["LEAVE"]}, None))
    assert ground.call_args.kwargs["question"] == "Count casual leave applications in May 2023"
    assert "medical" not in ground.call_args.kwargs["question"]


@pytest.mark.parametrize("subject", ["divisions", "departments", "business units", "projects", "people"])
def test_explicit_plural_antecedent_is_not_an_unresolved_person(subject):
    earlier = f"Rank {subject} by their employee count."
    validate_question(earlier + " Show only the top 10.", earlier, "only the top 10 please")


@pytest.mark.parametrize("question", ["What is their division?", "Show their status", "What was their count?"])
def test_their_without_an_explicit_antecedent_still_requires_resolution(question):
    with pytest.raises(ValueError, match="person"):
        validate_question(question, "Rafi works here", "his division?")


@pytest.mark.parametrize("changes", [
    [{"field": "measure", "action": "inherit", "value": column,
      "source_quote": "Give me their name, designation, joining date, and birth date"}
     for column in ("name", "designation", "joining date", "birth date")],
    [{"field": "measure", "action": "set", "value": "name, designation, joining date, birth date, division",
      "source_quote": "Give me their name, designation, joining date, and birth date; show their corresponding division also"}],
])
def test_department_division_incident_ignores_invalid_audit_but_preserves_question(monkeypatch, changes):
    question = "Show the name, designation, joining date, birth date, and division for employees in the System Design Department."
    out, llm = run(monkeypatch, "show their corresponding division also",
        "How many employees are in the System Design Department? Give me their name, designation, joining date, and birth date",
        answer(question, changes=changes))
    assert out["followup_resolved"] and out["effective_question"] == question
    assert llm.ainvoke.await_count == 1


# 2026-11-02: rewrite_validation.py is record-only by default
# (QUESTION_REWRITE_VALIDATION_ENFORCED=false). This is the exact rewrite that
# was refused live with "unresolved person reference" — its "his" refers to the
# name in the same sentence — and turned into "which person do you mean?".
def test_default_mode_uses_a_correct_rewrite_and_only_records_the_check(monkeypatch):
    rewrite = ("Rank all employees by their number of late days from February 2024 to December 2024, "
               "including Ashiqur Rahman Ashik, so his late days count can be compared to all other employees.")
    events = []
    monkeypatch.setattr(qr, "emit", lambda event, **data: events.append((event, data)))
    out, llm = run(monkeypatch, "Can you rank his late days count compared to all other employees?",
                   "Tell me how many days Ashiqur Rahman Ashik was late from February 2024 to December 2024",
                   answer(rewrite))
    assert out["effective_question"] == rewrite and out["followup_resolved"] is True
    assert llm.ainvoke.await_count == 1          # no wasted repair call
    advisories = [d for e, d in events if e == "question_rewrite_validation_advisory"]
    assert [d["error"] for d in advisories] == ["unresolved person reference"]


def test_enforced_mode_still_refuses_the_same_rewrite(monkeypatch):
    monkeypatch.setattr(settings, "question_rewrite_validation_enforced", True)
    rewrite = "Rank all employees by late days in 2024, so his count can be compared."
    out, _ = run(monkeypatch, "Can you rank his late days?",
                 "How many days was Ashiqur Rahman Ashik late in 2024?", [answer(rewrite), answer(rewrite)])
    assert out["route"] == "clarification_required"
