"""
app/modules/nl_query/intent/deterministic.py
─────────────────────────────────────────────
Decisions precise enough that spending an LLM call on them would add latency
and non-determinism for no accuracy gain (plan §2.4).

Every detector here is deliberately NARROW. A miss costs one classifier call
(the status quo); a false positive silently routes a real question somewhere
wrong. So each pattern must match the WHOLE message, never a substring — "hi,
how many loans were disbursed?" is a data question, not a greeting.

Pure chart re-renders and pure exports of the previous result are also handled
deterministically, but they live where they already did (viz_request.py and
export_detector.py) and now run BEFORE the classifier.
"""

from __future__ import annotations

import re
from typing import Optional

GREETING_RE = re.compile(
    r"^\s*(hello|hi|hey|good\s*(morning|afternoon|evening))[!.]?\s*$",
    re.IGNORECASE,
)

# These questions concern the assistant, not rows in the selected datasource.
# Match the entire message so a greeting/identity clause cannot hide a data task.
_PLATFORM_QUESTION_RE = re.compile(
    r"^\s*(?:(?:hello|hi|hey|good\s+(?:morning|afternoon|evening))\b[\s,!?.:—-]+)?"
    r"(?:who\s+are\s+you|what(?:\s+is|['’]s)\s+your\s+name|"
    r"(?:please\s+)?introduce\s+yourself|"
    r"(?:what\s+can\s+you\s+(?:do|help\s+(?:me\s+)?with)|how\s+can\s+you\s+help\s+me))"
    r"\s*[?!.]*\s*$",
    re.IGNORECASE,
)

# An acknowledgement is matched as a HEAD plus an all-positive TAIL, not as one
# whole-message pattern.
#
# MEASURED (intent gold C012): the whole-message version could not match
# "thanks, that's helpful" - the trailing clause defeated the $ anchor - so a
# user thanking the assistant was routed clarification_required and got asked a
# question back. That is the shape of a real user complaint.
#
# The allowlist keeps the module's discipline intact: the tail must consist
# ONLY of words that carry no data meaning, so "thanks, now show me the
# totals" and "ok but what about April?" still reach the classifier. Same
# technique as is_pure_reference() below.
ACKNOWLEDGEMENT_HEAD_RE = re.compile(
    r"^\s*(?:thanks|thank\s*(?:you|u)|thx|ty|ok(?:ay)?|great|cool|nice|perfect|"
    r"awesome|got\s+it|brilliant|lovely|excellent)\b",
    re.IGNORECASE,
)

# Words allowed AFTER the acknowledgement. Anything else means the message is
# doing more than acknowledging and must reach the classifier.
_POSITIVE_TAIL = frozenset({
    "that", "thats", "that's", "this", "it", "is", "was", "very", "really",
    "so", "much", "a", "lot", "helpful", "useful", "good", "great", "nice",
    "perfect", "clear", "exactly", "what", "i", "needed", "wanted", "looking",
    "for", "right", "correct", "brilliant", "excellent", "awesome", "cool",
    "fine", "ok", "okay", "thanks", "thank", "you", "super",
})


def is_acknowledgement(question: str) -> bool:
    """
    True when the whole message only acknowledges the previous answer.

    TWO WAYS TO QUALIFY, and the second exists because of a measured miss.

    MEASURED IN PRODUCTION (2026-10-05): "Very good" was not recognised. The head
    pattern has to match the FIRST word, and "very" is not a head word — so the
    function returned False before ever consulting the tail allowlist, which
    contains BOTH "very" and "good". The message fell through to the classifier,
    which called it "a data question that builds on your last question", and the
    pipeline opened the datasource and searched the schema for tables to answer
    the phrase "Very good".

    It was never one missing word. All of these failed the same way:
    "that's great", "that was helpful", "really nice", "very helpful", "so good",
    "exactly", "correct", "right".

    The vocabulary was already curated in _POSITIVE_TAIL (~40 words); the rule
    merely required the FIRST word to also appear in the shorter head list. So a
    message made ENTIRELY of that vocabulary now qualifies on its own. The
    whole-message discipline is what keeps this safe: anything carrying a real
    data word fails the all-positive test and still reaches the classifier —
    "nice, now show me the totals" and "ok but how many in April?" both do.

    THE CORRECTION GUARD IS NOT OPTIONAL. A correction fragment can be built
    entirely from appreciation vocabulary — "what I wanted" is what + i + wanted,
    all three in _POSITIVE_TAIL — and swallowing it as praise would route a
    correction to chat_node instead of letting correction_marker settle it.
    Found by testing the rule, not by reading it.
    """
    q = (question or '').strip()
    # Numeric detail is substantive: dropping digits during word extraction
    # turned "for 2025" into the positive-tail word "for", swallowing a
    # clarification reply before any context-aware gate could read it.
    if re.search(r"\d", q):
        return False
    words = re.findall(r"[a-z']+", q.lower())
    if not words:
        return False
    if correction_marker(q):
        return False

    head = ACKNOWLEDGEMENT_HEAD_RE.match(q)
    if head:
        tail = re.findall(r"[a-z']+", q[head.end():].lower())
        return all(w in _POSITIVE_TAIL for w in tail)
    return all(w in _POSITIVE_TAIL for w in words)

# Words that point back at something already said or shown.
_REFERENCE_RE = re.compile(
    r"\b(that|those|this|these|it|them|same|above|previous|earlier|again|last\s+one)\b",
    re.IGNORECASE,
)

# Words that carry no data meaning of their own. A message made ONLY of these
# plus reference words ("do the same again", "show me that") names nothing that
# could be queried — it can only be resolved against earlier context.
_FILLER = frozenset({
    "a", "an", "the", "do", "does", "did", "can", "could", "would", "will", "you",
    "me", "please", "show", "give", "get", "display", "repeat", "run", "now",
    "and", "then", "one", "more", "time", "for", "to", "of", "with", "like",
    "want", "i", "we", "us", "just", "also", "same", "that", "those", "this",
    "these", "it", "them", "above", "previous", "earlier", "again", "last",
    "what", "about", "how", "is", "was", "be", "in", "on", "as", "so",
})


# Criticism of the previous answer that carries NO new information: "Stupid",
# "that's wrong", "this is nonsense". Measured, and the reason this exists:
# "Stupid" was routed sql_query/correction (the small model correctly asked for
# clarification; the verifier overrode it), the SQL model was handed the word
# "Stupid" as a question, wrote SELECT 'Stupid' AS "comment", and the user got
# a generic failure. There IS no query that answers "you're wrong" — the only
# useful reply asks what was wrong.
#
# Whole-message only, like every detector here. "that's wrong, I meant 2023"
# names a correction and must still reach the classifier, which is why the
# pattern ends at the message end and why a trailing clause (", I meant …")
# stops it matching. Bare "no"/"nope" is deliberately NOT included: it is
# usually the answer to a clarifying question, not a complaint.
_NEGATIVE_WORD = (
    r"(?:not\s+(?:right|correct|true|what\s+i\s+(?:asked|wanted|meant))|"
    r"wrong|incorrect|false|stupid|nonsense|nonsensical|rubbish|useless|garbage|"
    r"crap|bullshit|bs|dumb|idiotic|meaningless|terrible|awful|bad|wtf|"
    r"(?:does\s*n[o']?t|do\s*n[o']?t)\s+make\s+(?:any\s+)?sense|makes\s+no\s+sense)"
)
# MEASURED (intent gold C021): "that number looks wrong" did not match - the
# subject group allowed a demonstrative and a linking verb but no NOUN between
# them - so a user disputing a figure had the complaint sent to SQL generation
# as if it were a question. An optional 1-2 word noun phrase and the
# perception verbs (looks/seems/appears) close it. Still whole-message only:
# "that number looks wrong, I meant 2023" names a correction and must reach
# the classifier.
NEGATIVE_FEEDBACK_RE = re.compile(
    r"^\s*(?:(?:that|this|it|these|those|the|your|my|you|your\s+answer|the\s+answer|the\s+result)"
    r"(?:\s+[a-z]+){0,2}?"
    # Apostrophe optional and smart-quote tolerant: people type "thats wrong".
    r"(?:['\u2019]?s|['\u2019]?re|\s+(?:is|are|was|were|looks?|looked|seems?|seemed|appears?))?\s+)?"
    r"(?:(?:so|totally|completely|absolutely|really|very|just|quite|utterly)\s+)?"
    + _NEGATIVE_WORD + r"\s*[!.?\s]*$",
    re.IGNORECASE,
)


def is_negative_feedback(question: str) -> bool:
    """True when the whole message only says the previous answer was bad."""
    return bool(NEGATIVE_FEEDBACK_RE.match(question or ""))


def deterministic_conversational(question: str) -> Optional[str]:
    """The conversational kind when the whole message matches, else None."""
    if GREETING_RE.match(question or ""):
        return "greeting"
    if _PLATFORM_QUESTION_RE.fullmatch(question or ""):
        return "platform_introduction"
    if is_acknowledgement(question):
        return "acknowledgement"
    return None


def is_pure_reference(question: str) -> bool:
    """
    True when the message only points at earlier context and names no data of
    its own — "do the same", "show that again". With no conversation history
    such a message cannot be resolved, so it is a clarification, not a query.
    """
    q = (question or "").strip()
    if not q or not _REFERENCE_RE.search(q):
        return False
    words = re.findall(r"[a-zA-Z]+", q.lower())
    return all(w in _FILLER for w in words)


# ── Relation markers, and the vagueness detector ────────────────────────────
#
# MEASURED on eval/datasets/intent_gold.jsonl (65 cases, structured variant):
# the 3B model never predicted `correction` or `topic_switch` at all. It
# collapsed toward `refinement` and `continuation`, so 5 relation errors were
# this one shape, AND settings.intent_escalate_relations is exactly
# "correction,topic_switch" - meaning the escalation that exists to double-check
# those two could never fire, because the label that triggers it was never
# emitted.
#
# Phrasing decides both of these more reliably than a small model does, so they
# move here. Whole-message discipline still applies where it can: the switch
# markers anchor at the start, and "instead" is deliberately EXCLUDED because
# "only the top 10 instead" is a refinement, not a topic change.
#
# No backslash-b in these patterns: (?![a-z]) does the same job. That is not
# style - a \b written through a patch script became a literal backspace byte
# once already, and the regex silently stopped matching.
# Idioms that OPEN with "no" and REASSURE rather than correct. A closed set, and
# small on purpose: these are complete fixed phrases, not an open vocabulary.
#
# MEASURED IN PRODUCTION (2026-10-07): "No problem, nothing to worry about" matched
# the bare `^no[,\s]+\S` branch below, and the damage compounded three times over —
#
#   correction_marker  -> True
#   is_acknowledgement -> False   (it bails on a correction marker, so the FREE
#                                  detector that should have ended the turn didn't)
#   normalize()        -> relation forced to "correction"
#   "correction" is in intent_escalate_relations, so the VERIFIER ran: 11,611 ms
#
# ~17 seconds, an escalation and two model calls, to answer "No problem". Every
# "no <reassurance>" was affected: no worries, no thanks, no need, no idea.
#
# The correction sense is unharmed because it reads differently: it either carries
# a comma ("No, I meant April" — the lookahead needs whitespace, so a comma never
# triggers it) or names what was actually wanted, which the first branch catches.
_NO_REASSURANCE = (
    r"problem|problems|worries|worry|thanks|thank\s+you|need|issue|issues|"
    r"idea|rush|hurry|offence|offense"
)

CORRECTION_MARKER_RE = re.compile(
    r"(?:^|[^a-z])(?:i|we)\s+(?:meant|wanted|asked\s+for)(?![a-z])"
    rf"|^\s*(?:no|nope)(?!\s+(?:{_NO_REASSURANCE})\b)[,\s]+\S",
    re.IGNORECASE,
)

TOPIC_SWITCH_MARKER_RE = re.compile(
    r"^\s*(?:forget\s+(?:that|it|this)|never\s*mind|scrap\s+that|"
    r"different\s+question|new\s+question|change\s+of\s+topic|"
    # Added after an audit found these phrasings unreachable: "switching gears"
    # cost a real turn (M4T3), and the rest are the same announcement in other
    # words. Start-anchored like the others, so "we are moving on to the next
    # quarter" is not a topic switch.
    r"switching\s+gears|moving\s+on|on\s+another\s+note|"
    r"unrelated(?:\s+question)?|something\s+else)(?![a-z])",
    re.IGNORECASE,
)

# Objects that name no data of their own.
_VAGUE_OBJECT = (
    r"(?:data|everything|all|report|info|information|details|stuff|numbers|"
    r"results?)"
)

# A whole message of generic verb + generic object: "show me the data",
# "report", "show me everything". There is nothing to query and no reference to
# resolve, so the only useful reply asks what they want.
#
# MEASURED: C017/C049/C052 were all routed sql_query, which sends a bare
# "report" to SQL generation as if it were a question. Anchored whole-message,
# so "show me the data for 2023" and "report of late arrivals by division"
# still reach the classifier.
VAGUE_REQUEST_RE = re.compile(
    r"^\s*(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+)?"
    r"(?:show|give|get|display|list|send|fetch|provide|make|generate)?"
    r"\s*(?:me\s+)?(?:the\s+|a\s+|an\s+)?" + _VAGUE_OBJECT + r"\s*[!.?\s]*$",
    re.IGNORECASE,
)


def correction_marker(question: str) -> bool:
    """True when the wording states the previous turn got it wrong."""
    return bool(CORRECTION_MARKER_RE.search(question or ""))


def topic_switch_marker(question: str) -> bool:
    """True when the wording abandons the current topic outright."""
    return bool(TOPIC_SWITCH_MARKER_RE.match(question or ""))


def is_vague_request(question: str) -> bool:
    """True when the whole message asks for data without naming any."""
    return bool(VAGUE_REQUEST_RE.match(question or ""))


# ── Can the stored result answer this follow-up at all? ─────────────────────
#
# MEASURED on eval/datasets/intent_gold.jsonl, structured variant: two route
# errors were the dangerous direction — reusing a stored result for a question it
# cannot possibly answer, which returns a confident number computed from the
# wrong rows.
#
#   C041  "how many employees are there in total?"   stored result: ["HOLIDAYS"]
#         from "How many holidays were there in March 2023?" — a different
#         subject entirely, so no reading of those rows answers it.
#   C037  "same for the whole year"                  stored result: ["LATE"]
#         from "How many late arrivals in May 2023?" — same subject, different
#         PERIOD. One month's count cannot yield a year's.
#
# Those need two different signals, which is why this returns a reason rather
# than a bool: C037 names no noun at all, so a content-word check cannot see it,
# and C041's period is unchanged, so a period check cannot see it.
#
# PERIOD IS CHECKED FIRST because it is the narrower signal — a message that
# names a new month or year is asking for different data whatever else it says,
# and reporting "column_mismatch" for it would send a reader looking at the
# wrong thing.
_RESULT_META_STOPWORDS = frozenset({
    # Vocabulary about the RESULT, not about data. "how many rows did that
    # return?" is answerable from any stored result, so these must never count
    # as a subject mismatch.
    "row", "rows", "record", "records", "entry", "entries", "return", "returned",
    "result", "results", "value", "values", "count", "total", "number", "numbers",
    "chart", "graph", "plot", "table", "among", "within", "using", "shown", "displayed",
    # Quantity and ordering: "only the top 10 please", "sort them descending"
    # re-slice what is already there and name no new subject.
    "one", "ones", "many", "much", "most", "least", "more", "less", "than",
    "first", "last", "top", "bottom", "only", "same", "whole", "each", "every",
    "all", "both", "sort", "order", "descending", "ascending", "asc", "desc",
    "rank", "ranked",
    # SUPERLATIVES belong to the same class as "most"/"least" above, which were
    # already here. Omitting them split identical questions: "which one is the
    # most?" reused the stored result correctly while "which one is highest?"
    # reported column_mismatch and re-queried for nothing (measured on the
    # multi-turn set, M7T4). Safe because these words name no subject — a message
    # whose only content word is an ordering adjective can only be asking about
    # the rows already on screen. "max"/"min" need no entry: subject_words()
    # already drops anything of three characters or fewer.
    "highest", "lowest", "largest", "smallest", "biggest", "greatest",
    "maximum", "minimum", "best", "worst",
    # Pronouns, determiners, auxiliaries, prepositions, discourse markers.
    # "there" is here for a measured reason: without it, C041's "are there"
    # matched "were there in March" in the previous question and the guard
    # silently did not fire.
    "that", "this", "these", "those", "them", "they", "their", "there", "then",
    "its", "the", "and", "for", "are", "was", "were", "been", "being", "have",
    "has", "had", "did", "does", "with", "without", "from", "into", "about",
    "over", "under", "between", "please", "just", "also", "again", "make",
    "show", "give", "list", "get", "display", "send", "fetch", "provide",
    "generate", "download", "export", "save", "want", "need", "like", "what",
    "which", "who", "whom", "whose", "how", "when", "where", "why", "can",
    "could", "would", "will", "shall", "should", "your", "our", "mine", "yours",
    "now", "yes", "not", "but", "instead", "anything", "everything", "something",
    # Correction vocabulary. These say a previous turn was wrong; they never name
    # the thing that was wanted, so they must not count as a subject.
    "meant", "wanted", "asked", "sorry", "rather", "actually", "else",
})

_PERIOD_RE = re.compile(
    r"(?:^|[^a-z0-9])(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
    r"jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?|20[0-9][0-9]|whole\s+year|full\s+year|"
    r"this\s+year|last\s+year|ytd|q[1-4]|quarter|monthly|yearly|daily|weekly)"
    r"(?![a-z0-9])",
    re.IGNORECASE,
)


def subject_words(question: str) -> set[str]:
    """
    The words in `question` that could name a subject — longer than three
    characters and not result meta-vocabulary.
    """
    return {
        w for w in re.findall(r"[a-z]+", (question or "").lower())
        if len(w) > 3 and w not in _RESULT_META_STOPWORDS
    }


def periods_named(text: str) -> set[str]:
    """Month names, years and relative period phrases mentioned in `text`."""
    return {m.group(1).lower() for m in _PERIOD_RE.finditer(text or "")}


# "top 10", "first 5", "bottom 3", "last 20" — a request for N rows.
_ROW_COUNT_RE = re.compile(r"\b(?:top|first|bottom|last)\s+(\d{1,4})\b", re.IGNORECASE)

# Asks for ARITHMETIC across rows. A query computes these exactly; a language
# model reading the rows does not — percentages and sums over dozens of rows are
# precisely where narrative models invent numbers.
_ARITHMETIC_RE = re.compile(
    r"\b(percent(?:age)?s?|share|proportion|ratio|average|avg|mean|median|sum|"
    r"total(?:s)?|cumulative|growth|difference)\b|%",
    re.IGNORECASE,
)


def result_cannot_answer(
    question: str, *, columns: tuple[str, ...] | list[str], previous_question: str = "",
    row_count: Optional[int] = None, allow_arithmetic: bool = False,
) -> Optional[str]:
    """
    "row_shortfall" / "needs_arithmetic" / "period_change" / "column_mismatch"
    when the stored result cannot answer `question`, else None.

    row_shortfall     MEASURED (C059): "make it top 10" was answered from a
                      top-3 result. A request for more rows than exist cannot be
                      read out of them.
    needs_arithmetic  MEASURED (M5T5): "what percentage is each division?" over
                      78 rows was handed to the narrative model to compute.
                      With two or more rows any percentage/share/average/sum is
                      computed — by SQL, exactly. A single row may legitimately
                      already BE the total, so it is left alone.
    Both need `row_count`; without it (older callers) they stay inert.

    Compared against the stored result's COLUMN NAMES and the question that
    produced it, because either can carry the subject: a column may be a cryptic
    code (PYEMPNAM) while the question says "employee", and vice versa. Matching
    is a four-character prefix so "employees" reaches "employee" and "division"
    reaches "divisions" without a stemmer.

    Returns None whenever it cannot tell — a question made only of meta-words
    ("how many rows did that return?") names no subject to compare, and guessing
    there would reroute a follow-up that the stored rows answer perfectly well.
    """
    if row_count is not None:
        m = _ROW_COUNT_RE.search(question or "")
        if m and int(m.group(1)) > row_count:
            return "row_shortfall"
        if not allow_arithmetic and row_count >= 2 and _ARITHMETIC_RE.search(question or ""):
            return "needs_arithmetic"

    asked = periods_named(question)
    if asked and not (asked & periods_named(previous_question)):
        return "period_change"

    haystack = " ".join(list(columns or ()) + [previous_question or ""]).lower()
    words = subject_words(question)
    if words and not any(w[:4] in haystack for w in words):
        return "column_mismatch"
    return None


def correction_names_new_data(question: str) -> bool:
    """
    True when the message says the previous turn was wrong AND names what was
    actually wanted.

    MEASURED (intent gold C040): "sorry, I wanted early departures not late
    arrivals" was routed clarification_required, so a correction carrying a
    complete, actionable request was answered with a question instead of a query.
    Its relation was already being forced to `correction`; the ROUTE was what got
    lost.

    The distinction that makes this safe: a correction NAMING something is a
    query, and a correction naming nothing is genuinely a clarification.

        "sorry, I wanted early departures not late arrivals"  -> True
        "no I meant 2022"                                     -> True
        "no I meant"                                          -> False
        "no, I wanted that"                                   -> False

    periods_named() is checked as well as subject_words(), because subject_words
    matches [a-z]+ only and a bare year is therefore invisible to it - "no I
    meant 2022" names new data and has no alphabetic subject at all.
    """
    if not correction_marker(question):
        return False
    return bool(subject_words(question) or periods_named(question))


# ─────────────────────────────────────────────────────────────────────────────
# @schema-exploration mode token
# ─────────────────────────────────────────────────────────────────────────────
#
# A user who writes `@schema-exploration` in a message is asking ABOUT the
# schema — which tables and columns hold a concept, how they relate — and not
# for data. Unlike every other detector in this module this one is a SUBSTRING
# match, deliberately: the token is an explicit, unambiguous mode switch the
# user typed on purpose (it is offered by the glossary "@" picker as a built-in
# entry), so it cannot be a false positive the way a bare "hi" inside a longer
# question could. It is checked before every other intent decision so that it
# always wins, and no LLM call is ever spent on recognising it.
#
# Accepted spellings: `@schema-exploration`, `@schema_exploration`,
# `@schemaexploration`, any letter case, anywhere in the message. The lookbehind
# keeps "email@schema-exploration.example" (an address, not a token) from
# matching, and the trailing boundary keeps "@schema-explorations" from
# matching — a narrower token is safer than a wider one here, since a miss
# costs one ordinary SQL turn while a false match silently disables live data.
SCHEMA_EXPLORATION_TOKEN = "@schema-exploration"
SCHEMA_EXPLORATION_TOKEN_RE = re.compile(
    r"(?<![\w@.])@schema[-_]?exploration(?![\w-])",
    re.IGNORECASE,
)


def strip_schema_exploration_token(question: str) -> tuple[bool, str]:
    """
    (found, cleaned) — whether the message carries the mode token, and the
    message with every occurrence removed and whitespace tidied.

    The cleaned text is what retrieval embeds and the model reads: the literal
    token carries no meaning about the schema and would only pull the question
    embedding toward the words "schema" and "exploration".
    """
    text = question or ""
    if not SCHEMA_EXPLORATION_TOKEN_RE.search(text):
        return False, text
    cleaned = SCHEMA_EXPLORATION_TOKEN_RE.sub(" ", text)
    # Collapse the gap the token left, and drop a dangling separator it may
    # have been attached to ("@schema-exploration, where is X?" -> "where is X?").
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = re.sub(r"^[\s,;:.\-–—]+", "", cleaned).strip()
    return True, cleaned
