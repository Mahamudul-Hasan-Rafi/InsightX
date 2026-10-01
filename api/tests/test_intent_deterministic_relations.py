"""
tests/test_intent_deterministic_relations.py
─────────────────────────────────────────────
Wording decides some intent facts more reliably than a 3B model infers them.

MEASURED on eval/datasets/intent_gold.jsonl (65 cases, structured variant), and
this is the whole reason these detectors exist:

  * the lightweight model never predicted `correction` or `topic_switch` at all,
    collapsing both into refinement/continuation — 5 relation errors of one shape;
  * settings.intent_escalate_relations is literally "correction,topic_switch", so
    the escalation built to double-check those two could never fire, because the
    label that triggers it was never emitted;
  * "show me the data", "show me everything" and a bare "report" were routed
    sql_query, handing SQL generation a message that names no data at all.

Route accuracy 72.3% -> 92.3%, macro-F1 62.4% -> 93.3%, relation 78.5% -> 83.1%.

THE VERIFIER MUST NOT UNDO A DETERMINISTIC DECISION
───────────────────────────────────────────────────
Forcing relation=correction/topic_switch is exactly what TRIGGERS escalation, so
the first version summoned the verifier with a deterministic label and then let
the verifier overwrite it — C005/C039 came back `refinement`, C042 `new_topic`.
normalize() is now applied to the verifier's contract too: it fixes what code can
decide with certainty, so it has to be the LAST word, not the first.

NO BACKSLASH-B IN THESE PATTERNS
────────────────────────────────
(?![a-z]) does the same job. Not style: a backslash-b written through a patch
script became a literal backspace byte once already and the regex silently
stopped matching, which is exactly the kind of failure a whole-message detector
cannot survive.
"""
from __future__ import annotations

import inspect

import pytest

from app.modules.nl_query.intent import classifier as C
from app.modules.nl_query.intent.clarification import TEMPLATES, clarification_text
from app.modules.nl_query.intent.deterministic import (
    correction_marker,
    correction_names_new_data,
    deterministic_conversational,
    is_negative_feedback,
    is_vague_request,
    topic_switch_marker,
)


# ── acknowledgement: the C012 complaint shape ───────────────────────────────

@pytest.mark.parametrize("q", [
    "thanks", "thank you", "thx", "ty", "ok", "okay", "great", "got it",
    "thanks, that's helpful", "thanks that was very helpful",
    "thank you, exactly what I needed", "perfect, thanks", "ok great",
    "nice, very clear", "got it, thanks",
])
def test_an_acknowledgement_is_recognised_even_with_a_trailing_clause(q):
    """
    The whole-message version could not match "thanks, that's helpful" — the
    trailing clause defeated its $ anchor — so a user thanking the assistant was
    routed clarification_required and asked a question back.
    """
    assert deterministic_conversational(q) == "acknowledgement"


@pytest.mark.parametrize("q", [
    "thanks, now show me the totals",
    "ok but what about April?",
    "great, break that down by division",
    "ok now export it",
    "how many employees joined in 2023?",
])
def test_an_acknowledgement_carrying_a_real_request_still_reaches_the_classifier(q):
    assert deterministic_conversational(q) is None


def test_a_greeting_with_a_question_attached_is_not_a_greeting():
    assert deterministic_conversational("hello") == "greeting"
    assert deterministic_conversational("hi, how many employees?") is None


# ── negative feedback: the C021 complaint shape ─────────────────────────────

@pytest.mark.parametrize("q", [
    "that's wrong", "thats wrong", "this is nonsense", "stupid",
    "that number looks wrong", "the result seems incorrect",
    "your answer is wrong", "this total looks bad", "that looks wrong",
])
def test_criticism_is_recognised_including_a_noun_between_subject_and_verb(q):
    """C021: the subject group allowed a demonstrative and a linking verb but no
    NOUN between them, so "that number looks wrong" was sent to SQL generation
    as if it were a question."""
    assert is_negative_feedback(q) is True


@pytest.mark.parametrize("q", [
    "that's wrong, I meant 2023",          # names a correction — must be classified
    "show me the bad records",
    "which division is worst?",
    "how many wrong entries are there?",
    "list employees with bad attendance",
    "no",                                   # usually answers a clarifying question
])
def test_criticism_detection_stays_whole_message(q):
    assert is_negative_feedback(q) is False


# ── relation markers ────────────────────────────────────────────────────────

@pytest.mark.parametrize("q", [
    "no I meant June", "no I meant 2022", "I meant the other one",
    "no, I asked for 2021",
    "sorry, I wanted early departures not late arrivals",
    "that is wrong, I meant 2022",
])
def test_correction_wording_is_recognised(q):
    assert correction_marker(q) is True


@pytest.mark.parametrize("q", [
    "sorry, can you show me the divisions?",   # polite new request, not a correction
    "which employees wanted leave?",
    "no",
    "how many employees joined in 2023?",
])
def test_correction_wording_does_not_over_match(q):
    assert correction_marker(q) is False


@pytest.mark.parametrize("q", [
    "forget that, show me leave balances instead",
    "never mind, how many holidays?",
    "different question: how many divisions?",
])
def test_topic_switch_wording_is_recognised(q):
    assert topic_switch_marker(q) is True


@pytest.mark.parametrize("q", [
    "what about holidays instead?",   # "instead" alone is ambiguous
    "only the top 10 instead",        # a refinement, not a topic change
    "show me that again",
])
def test_instead_alone_is_not_a_topic_switch(q):
    """Deliberately excluded: "only the top 10 instead" refines the current
    topic. Precision over recall — a missed switch costs one classifier call,
    a false one discards the topic the user is still on."""
    assert topic_switch_marker(q) is False


# ── vagueness ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("q", [
    "show me the data", "show me everything", "report", "give me a report",
    "show me all", "can you show me the data?", "the details",
])
def test_a_message_naming_no_data_is_vague(q):
    assert is_vague_request(q) is True


@pytest.mark.parametrize("q", [
    "show me the data for 2023",
    "report of late arrivals by division",
    "how many employees joined in 2023?",
    "list each division name",
    "download that as csv",
    "export all employees to excel",
])
def test_vagueness_detection_stays_whole_message(q):
    assert is_vague_request(q) is False


def test_the_vague_request_reason_has_its_own_template():
    """clarification_text falls back to a generic line for an unknown reason, so
    a new reason without a template degrades silently rather than loudly."""
    assert "vague_request" in TEMPLATES
    text = clarification_text(None, "vague_request")
    assert text == TEMPLATES["vague_request"]
    assert "?" in text


# ── the invariants ──────────────────────────────────────────────────────────

def test_normalize_is_applied_to_the_verifier_contract_too():
    """
    Forcing correction/topic_switch is what TRIGGERS escalation, so without this
    the verifier silently undid the decision that summoned it.
    """
    src = inspect.getsource(C.classify_turn)
    after = src[src.index("if verifier.contract is not None:"):]
    assert "normalize(" in after.split("decision = IntentDecision")[0]
    assert "question=question" in after.split("decision = IntentDecision")[0]


def test_the_markers_avoid_backslash_b():
    """A backslash-b written through a patch script became a literal backspace
    byte once already; the regex then matched nothing and said nothing."""
    from app.modules.nl_query.intent import deterministic as D

    for name in ("CORRECTION_MARKER_RE", "TOPIC_SWITCH_MARKER_RE",
                 "VAGUE_REQUEST_RE", "ACKNOWLEDGEMENT_HEAD_RE"):
        pattern = getattr(D, name).pattern
        assert "\x08" not in pattern, f"{name} contains a literal backspace"


def test_the_runner_front_end_mirrors_production():
    """
    The benchmark measured a path production does not use: greetings,
    acknowledgements, bare back-references and criticism are all decided before
    any classifier runs. Omitting them understated the structured variant by 8 of
    65 cases.
    """
    from eval.intent_runner import front_end_decision

    src = inspect.getsource(front_end_decision)
    for fn in ("deterministic_conversational", "is_pure_reference",
               "is_negative_feedback", "is_vague_request"):
        assert fn in src, f"runner front end is missing {fn}"


# ── a correction that names something is a query, not a clarification ────────

@pytest.mark.parametrize("q", [
    "sorry, I wanted early departures not late arrivals",   # C040
    "no I meant June",
    "no I meant 2022",                    # a bare year: no alphabetic subject
    "that is wrong, I meant 2022",
    "I meant the divisions not the departments",
    "no, I asked for 2021",
    "no I meant last year",
])
def test_a_correction_naming_what_was_wanted_is_actionable(q):
    """
    C040 was routed clarification_required — the assistant asked a question back
    at a message that had just told it exactly what to run. Its relation was
    already being forced to `correction`; the ROUTE was what got lost, which is
    why fixing the relation alone did not fix the case.
    """
    assert correction_names_new_data(q) is True


@pytest.mark.parametrize("q", [
    "no I meant",
    "no, I wanted that",
    "sorry, I meant that one",
    "no I meant something else",
])
def test_a_correction_naming_nothing_stays_a_clarification(q):
    """These genuinely have nothing to query. Asking is the right reply."""
    assert correction_names_new_data(q) is False


@pytest.mark.parametrize("q", [
    "how many employees joined in 2023?",
    "sorry, can you show me the divisions?",
    "no",
])
def test_messages_that_are_not_corrections_are_not_rescued(q):
    assert correction_names_new_data(q) is False


def test_a_bare_year_counts_even_though_it_has_no_letters():
    """
    subject_words() matches [a-z]+ only, so "2022" is invisible to it. Without
    the period check alongside, "no I meant 2022" would have read as naming
    nothing and stayed a clarification.
    """
    from app.modules.nl_query.intent.deterministic import periods_named, subject_words

    assert subject_words("no I meant 2022") == set()
    assert periods_named("no I meant 2022") == {"2022"}
    assert correction_names_new_data("no I meant 2022") is True


def test_the_correction_verbs_never_count_as_a_subject():
    from app.modules.nl_query.intent.deterministic import subject_words

    for w in ("meant", "wanted", "asked", "sorry", "rather", "actually", "else"):
        assert w not in subject_words(f"no I {w} it")


def test_the_reroute_clears_the_clarification_flag_too():
    """
    normalize()'s requires_clarification sync reads contract.route and runs
    BEFORE this guard, so without clearing the flag explicitly the contract would
    claim sql_query while still asserting it needs clarification.
    """
    from app.modules.nl_query.intent.classifier import normalize
    from app.modules.nl_query.intent.contract import IntentContract
    from app.modules.nl_query.intent.history import PreviousResultMeta

    contract = IntentContract(route="clarification_required", relation="continuation",
                              requires_clarification=True)
    out, notes = normalize(
        contract, has_history=True, previous_result=PreviousResultMeta(available=False),
        question="sorry, I wanted early departures not late arrivals",
    )
    assert out.route == "sql_query"
    assert out.requires_clarification is False
    assert out.relation == "correction"
    assert "correction_with_new_data_rerouted_to_sql" in notes


def test_it_only_rescues_a_clarification_never_hijacks_another_route():
    """Narrow by design: a correction that reached sql_query or
    previous_result_action is already being handled."""
    from app.modules.nl_query.intent.classifier import normalize
    from app.modules.nl_query.intent.contract import IntentContract
    from app.modules.nl_query.intent.history import PreviousResultMeta

    for route in ("sql_query", "conversational", "schema_exploration"):
        contract = IntentContract(route=route, relation="continuation",
                                  requires_clarification=False)
        out, notes = normalize(
            contract, has_history=True,
            previous_result=PreviousResultMeta(available=False),
            question="no I meant June",
        )
        assert out.route == route, route
        assert "correction_with_new_data_rerouted_to_sql" not in notes, route


# ── A reroute guard must not undo the wording's decision ─────────────────────
#
# MEASURED on eval/datasets/orbhrm_multiturn.jsonl: the marker forcing above
# fired correctly and was then overwritten INSIDE normalize() by the three
# `answer_*_rerouted_to_sql` guards, which recomputed the relation from
# `contract.relation` — the ORIGINAL contract — rather than from the value the
# forcing had just written into `updates`. Both notes were appended, so the log
# recorded a contradiction:
#
#   "that is wrong, I meant 2022"
#     notes    ['relation_forced_correction_marker', 'answer_period_change_rerouted_to_sql']
#     relation continuation          <- correction was overwritten
#
# This is the same class of defect as test_normalize_is_applied_to_the_verifier_
# contract_too above (a deterministic decision silently undone) — that one was
# fixed for the VERIFIER and missed inside normalize itself. Consequences: a lost
# topic_switch lets context_policy hand SQL generation the abandoned topic's SQL,
# a lost correction never tells it the previous answer was wrong, and because
# escalation_reasons() reads the normalised relation, the
# correction/topic_switch double-check is skipped exactly when two signals
# disagree.

@pytest.mark.parametrize("model_relation, question, expected", [
    ("continuation", "that is wrong, I meant 2022", "correction"),
    ("refinement", "that is wrong, I meant 2022", "correction"),
    ("continuation", "forget that, how many holidays were there in March 2023?", "topic_switch"),
    ("refinement", "never mind, how many employees joined in 2023?", "topic_switch"),
])
def test_a_reroute_guard_preserves_a_relation_the_wording_settled(
    model_relation, question, expected,
):
    from app.modules.nl_query.intent.classifier import normalize
    from app.modules.nl_query.intent.contract import IntentContract
    from app.modules.nl_query.intent.history import PreviousResultMeta

    contract = IntentContract(route="previous_result_action", relation=model_relation,
                              result_operation="answer")
    out, notes = normalize(
        contract, has_history=True,
        # One row, and about a different period, so a reroute guard is guaranteed
        # to fire and recompute the relation.
        previous_result=PreviousResultMeta(available=True, row_count=1, columns=("LATE",)),
        question=question,
        previous_question="How many late arrivals in May 2023?",
    )
    assert out.route == "sql_query", "the guard should still reroute"
    assert any(n.endswith("_rerouted_to_sql") for n in notes), notes
    assert out.relation == expected, f"{notes} -> {out.relation}"


def test_a_reroute_guard_still_repairs_a_relation_nothing_settled():
    """
    The guards' own fallback must survive the fix: when no marker fired, an
    INDEPENDENT relation still becomes `continuation` (needing earlier context to
    resolve the question means the turn was never independent) and a dependent
    one is left alone.
    """
    from app.modules.nl_query.intent.classifier import normalize
    from app.modules.nl_query.intent.contract import IntentContract
    from app.modules.nl_query.intent.history import PreviousResultMeta

    meta = PreviousResultMeta(available=True, row_count=1, columns=("EMPLOYEE_COUNT",))
    for model_relation, expected in (("new_topic", "continuation"),
                                     ("topic_switch", "continuation"),
                                     ("continuation", "continuation"),
                                     ("refinement", "refinement")):
        contract = IntentContract(route="previous_result_action", relation=model_relation,
                                  result_operation="answer")
        out, notes = normalize(
            contract, has_history=True, previous_result=meta,
            question="break that down by division",
            previous_question="How many employees are there in the employee master?",
        )
        assert out.route == "sql_query", model_relation
        assert out.relation == expected, f"{model_relation}: {out.relation} ({notes})"


def test_superlatives_are_ordering_vocabulary_not_a_subject():
    """
    MEASURED (multi-turn M7T4): `_RESULT_META_STOPWORDS` carried "most"/"least"
    but not "highest"/"lowest", so two ways of asking one question routed
    oppositely — "which one is the most?" read the stored rows while "which one
    is highest?" reported column_mismatch and re-queried for nothing.

    A message whose only content word is an ordering adjective can only be asking
    about the rows already on screen, which is why this cannot leak.
    """
    from app.modules.nl_query.intent.deterministic import result_cannot_answer

    columns = ("DIVISION_NAME", "LEAVE_APPLICATIONS")
    for question in ("which one is the most?", "which one is highest?",
                     "which is the largest?", "which one is lowest?",
                     "which is best?", "and the smallest?"):
        assert result_cannot_answer(
            question, columns=columns, previous_question="only for April 2023",
        ) is None, question

    # ...and a superlative attached to a subject the result does NOT hold must
    # still reroute, or the guard would have been widened rather than completed.
    assert result_cannot_answer(
        "show me the highest salary", columns=columns,
        previous_question="only for April 2023",
    ) == "column_mismatch"
