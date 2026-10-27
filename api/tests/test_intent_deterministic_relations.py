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


def test_a_correction_naming_new_data_is_rerouted_to_sql():
    """
    "sorry, I wanted early departures" says exactly what to run, so it is a
    query, not a clarification. (Before intent-v6 this test also checked that a
    separate requires_clarification flag was cleared; that duplicate field no
    longer exists, so the route alone carries the decision.)
    """
    from app.modules.nl_query.intent.classifier import normalize
    from app.modules.nl_query.intent.contract import IntentContract
    from app.modules.nl_query.intent.history import PreviousResultMeta

    contract = IntentContract(route="clarification_required", relation="follow_up")
    out, notes = normalize(
        contract, has_history=True, previous_result=PreviousResultMeta(available=False),
        question="sorry, I wanted early departures not late arrivals",
    )
    assert out.route == "sql_query"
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
    ("follow_up", "that is wrong, I meant 2022", "correction"),
    ("follow_up", "forget that, how many holidays were there in March 2023?", "new_topic"),
    ("follow_up", "never mind, how many employees joined in 2023?", "new_topic"),
    # A pre-v6 label from the model is translated first, then settled the same way.
    ("refinement", "that is wrong, I meant 2022", "correction"),
    ("continuation", "forget that, how many holidays were there in March 2023?", "new_topic"),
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
    INDEPENDENT relation still becomes `follow_up` (needing earlier context to
    resolve the question means the turn was never independent) and a dependent
    one is left alone.
    """
    from app.modules.nl_query.intent.classifier import normalize
    from app.modules.nl_query.intent.contract import IntentContract
    from app.modules.nl_query.intent.history import PreviousResultMeta

    meta = PreviousResultMeta(available=True, row_count=1, columns=("EMPLOYEE_COUNT",))
    for model_relation, expected in (("new_topic", "follow_up"),
                                     ("topic_switch", "follow_up"),     # pre-v6 label, translated
                                     ("follow_up", "follow_up"),
                                     ("correction", "correction")):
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


# ── Appreciation that does not start with a head word ────────────────────────
#
# MEASURED IN PRODUCTION (2026-10-05): "Very good" was not recognised as an
# acknowledgement. ACKNOWLEDGEMENT_HEAD_RE must match the FIRST word, "very" is
# not a head word, and the function returned False before consulting the tail
# allowlist — which contains BOTH "very" and "good". The message fell through to
# the classifier, which labelled it "a data question that builds on your last
# question", and the pipeline opened the datasource and searched the schema for
# tables to answer the phrase "Very good".
#
# Same failure class as the "Stupid" incident: a message with no data content
# reaching SQL generation, which then has to invent something to answer.

@pytest.mark.parametrize("message", [
    "Very good", "very good", "that's great", "that was helpful", "really nice",
    "very helpful", "so good", "exactly", "correct", "right",
    # the head-word route must keep working
    "thanks", "thanks, that is helpful", "perfect", "ok",
])
def test_appreciation_is_recognised_without_a_head_word(message):
    assert deterministic_conversational(message) == "acknowledgement", message


@pytest.mark.parametrize("message", [
    # A real request survives anywhere in the message — the whole-message rule.
    "nice, now show me the totals",
    "great, what about 2023?",
    "ok but how many in April?",
    "show me the data",
    "how many employees are there?",
    # A correction built ENTIRELY from appreciation vocabulary: what + i + wanted
    # are all in _POSITIVE_TAIL. Without the correction_marker guard this reads
    # as praise and the correction never reaches the classifier.
    "what i wanted",
    "no I meant 2022",
    "sorry, I wanted early departures not late arrivals",
    # Criticism belongs to is_negative_feedback, which routes to a clarification
    # that asks what to fix — not to chat_node.
    "that is wrong",
])
def test_a_message_carrying_real_content_is_not_praise(message):
    assert deterministic_conversational(message) != "acknowledgement", message


def test_a_greeting_is_still_a_greeting_not_an_acknowledgement():
    """GREETING_RE runs first; "good morning" must not be swallowed by the
    broadened appreciation rule, which would lose the greeting reply."""
    assert deterministic_conversational("good morning") == "greeting"


# ─────────────────────────────────────────────────────────────────────────────
# "No <reassurance>" is not a correction
# ─────────────────────────────────────────────────────────────────────────────
#
# PRODUCTION, 2026-10-07: "No problem, nothing to worry about" matched
# CORRECTION_MARKER_RE's `^no[,\s]+\S` branch, and the cost compounded —
# is_acknowledgement bails on a correction marker, so the FREE detector missed
# it; normalize() then forced relation="correction"; "correction" is in
# intent_escalate_relations, so the verifier ran for 11,611 ms. ~17 seconds to
# answer "No problem".

@pytest.mark.parametrize("question", [
    "No problem, nothing to worry about",
    "no problem",
    "No worries",
    "no thanks",
    "no need, thanks",
    "No idea",
    "no issues at all",
    "no rush",
])
def test_a_reassurance_opening_with_no_is_not_a_correction(question):
    from app.modules.nl_query.intent.deterministic import correction_marker

    assert not correction_marker(question)


@pytest.mark.parametrize("question", [
    "No, I meant April",
    "no, show me May instead",
    "nope, that is wrong",
    "no that is not it",
    # The comma form is untouched by the exclusion: the lookahead requires
    # whitespace after "no", so a comma can never reach it. Without this case a
    # future "simplification" to a bare word-list could silently lose it.
    "No, problem is with the numbers",
    "I wanted early departures, not late arrivals",
    "we asked for the Accounts division",
])
def test_a_real_correction_still_matches(question):
    from app.modules.nl_query.intent.deterministic import correction_marker

    assert correction_marker(question)


def test_the_exclusion_is_a_closed_set_not_an_open_vocabulary():
    """
    This is the ONE kind of regex the intent layer still accepts: a bounded list
    of fixed idioms. If it ever starts growing per incident it has become the
    open-vocabulary matching that was removed from this layer — the gate exists
    for that.
    """
    from app.modules.nl_query.intent.deterministic import _NO_REASSURANCE

    assert len(_NO_REASSURANCE.split("|")) <= 16


# ─────────────────────────────────────────────────────────────────────────────
# Conversational replies name THIS datasource, not another product's
# ─────────────────────────────────────────────────────────────────────────────
#
# PRODUCTION, 2026-10-07: asked "No problem, nothing to worry about" on the HR
# source, the assistant replied "Which entity? (e.g., customers, sales,
# face-verification logs)". None of those exist in that database and two come
# from a different product. The prompt named no datasource at all, so the model
# filled the gap from its own priors.

_HR = "employee, payroll, attendance, leave, benefits, tax"


def test_the_system_prompt_tells_the_model_which_datasource_is_selected():
    from app.modules.nl_query.agent.nodes.chat_node import _subject_line

    line = _subject_line(_HR)
    assert "employee" in line and "payroll" in line
    assert "never name a subject this data source does not hold" in line.lower()


def test_no_subjects_adds_nothing_rather_than_guessing():
    """
    A datasource with no annotations yields no blurb. The prompt then reads
    exactly as it did before — a WRONG subject line is worse than none.
    """
    from app.modules.nl_query.agent.nodes.chat_node import _subject_line

    assert _subject_line("") == ""


def test_the_greeting_names_the_real_subjects():
    from app.modules.nl_query.agent.nodes.chat_node import _greeting_response

    greeting = _greeting_response(_HR)
    assert "employee" in greeting and "payroll" in greeting
    assert greeting.startswith("Hello! I'm InsightX Assistant")


def test_the_greeting_still_works_with_no_subjects():
    from app.modules.nl_query.agent.nodes.chat_node import _greeting_response

    greeting = _greeting_response("")
    assert "This data source covers" not in greeting
    assert "Schema exploration" in greeting, "the rest of the welcome is unchanged"


def test_no_hardcoded_business_domain_survives_in_chat_node():
    """
    The specific words that were being shown to the wrong users.

    Source-level on purpose — each of these was added by someone who had a
    different datasource open, so pinning only the strings that exist TODAY would
    not catch the next one. COMMENTS ARE STRIPPED FIRST: this module documents the
    removed examples verbatim, in the comment explaining why they went, and a test
    that forbids naming a bug in a comment makes the code less explainable rather
    than more.
    """
    import inspect

    from app.modules.nl_query.agent.nodes import chat_node

    code = "\n".join(
        line for line in inspect.getsource(chat_node).splitlines()
        if not line.lstrip().startswith("#")
    ).lower()
    for foreign in ("face verification", "accounts were opened", "deposits",
                    "customers by balance"):
        assert foreign not in code, (
            f"{foreign!r} is one datasource's vocabulary hardcoded into a reply "
            "every datasource sees"
        )


# ── Clarification templates ──────────────────────────────────────────────────

def test_the_subject_templates_name_this_datasource():
    from app.modules.nl_query.intent.clarification import clarification_text

    for reason in ("ambiguous", "vague_request"):
        out = clarification_text(None, reason, subjects=_HR)
        assert "employee" in out and "payroll" in out


def test_vague_request_no_longer_hardcodes_hr_examples_for_every_source():
    """
    The old template said "for example headcount, attendance or leave" — shown
    unchanged on EKYC, which holds none of those.
    """
    from app.modules.nl_query.intent.clarification import clarification_text

    out = clarification_text(None, "vague_request", subjects="applicant, verification, district")
    assert "headcount" not in out
    assert "applicant" in out


def test_omitting_subjects_leaves_every_template_byte_identical():
    """
    Legacy mode routes through clarification_text(None, "ambiguous") with no
    subjects and must be unchanged — that is what makes legacy a true rollback.
    """
    from app.modules.nl_query.intent.clarification import (
        AMBIGUOUS_RESPONSE, TEMPLATES, clarification_text,
    )

    assert clarification_text(None, "ambiguous") == AMBIGUOUS_RESPONSE
    for reason, template in TEMPLATES.items():
        assert clarification_text(None, reason) == template


def test_a_usable_generated_question_still_wins_over_both():
    from app.modules.nl_query.intent.clarification import clarification_text

    question = "Do you mean leave taken, or leave remaining?"
    assert clarification_text(question, "ambiguous", subjects=_HR) == question


def test_subject_templates_only_cover_reasons_that_offer_examples():
    """
    The other templates ask for the missing detail without naming any data, so
    there is nothing in them for a domain to be wrong about — and every one added
    here is another string that can drift.
    """
    from app.modules.nl_query.intent.clarification import SUBJECT_TEMPLATES, TEMPLATES

    assert set(SUBJECT_TEMPLATES) == {"ambiguous", "vague_request"}
    assert set(SUBJECT_TEMPLATES) <= set(TEMPLATES), "each must have a no-subjects fallback"


# ── The blurb lookup degrades, never fails the turn ──────────────────────────

def test_a_blurb_failure_does_not_fail_a_conversational_turn():
    """
    The subject list is a nicety on a reply that was about to succeed. A metadata
    DB hiccup must cost the wording, not the answer.
    """
    import asyncio

    from app.modules.nl_query.agent.nodes.chat_node import _subjects

    class _Exploding:
        async def execute(self, *_a, **_k):
            raise RuntimeError("metadata DB is down")

    state = {"datasource_id": "ds", "tenant_id": "t", "schema_name": "s"}
    assert asyncio.run(_subjects(state, _Exploding())) == ""


def test_the_reply_subject_list_is_shorter_than_the_domain_checks():
    """
    Different jobs. The domain check wants BREADTH — a subject missing from its
    list is a question it may wrongly refuse. A human reply wants the gist: the
    model echoes the list back verbatim, and all 18 tags read as a dumped column
    list rather than a sentence.
    """
    from app.modules.nl_query.agent.nodes.chat_node import _MAX_SUBJECTS_IN_REPLY
    from app.modules.nl_query.intent.conversational_gate import trim_blurb_for_reply

    full = ("employee, payroll, attendance, leave, benefits, tax, organization, "
            "workflow, calendar, profile, history, gratuity, provident fund, "
            "leadership, promotion, audit, access control, movement")
    short = trim_blurb_for_reply(full, _MAX_SUBJECTS_IN_REPLY)
    assert len(short) < len(full)
    assert full.startswith(short), "a prefix of the real tags, never a reworded one"
    assert not short.endswith(",")
