"""Narrow factual checks on a follow-up rewrite, independent of model audits.

This is not a semantic equivalence judge or a code-domain resolver. In particular,
capitalization alone cannot distinguish a person's name from a business attribute.
Checks below use literal numbers/codes, explicitly negated replacements, anchored
person references and evidenced scope changes. Audit quotes never authorize facts.
"""
from __future__ import annotations

import re
import unicodedata

_NUMBER = re.compile(r"(?<!\w)\d+(?:\.\d+)?(?!\w)")
_CODE = re.compile(r"(?<!\w)[A-Za-z]{1,12}[-_]?\d+[A-Za-z0-9_-]*(?!\w)")
_MONTH = re.compile(r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december)\b", re.I)
_CONNECTORS = {"a", "an", "the", "from", "to", "through", "for", "in", "of", "during", "between", "and", "is", "are", "was", "were"}


def words(value: str) -> list[str]:
    value = unicodedata.normalize("NFKC", value).casefold()
    tokens = re.findall(r"[^\W_]+", value, re.UNICODE)
    def singular(token):
        if any(c.isdigit() for c in token):
            return token
        if token.endswith("ies") and len(token) > 4:
            return token[:-3] + "y"
        if token.endswith(("sses", "ches", "shes", "xes", "zes")):
            return token[:-2]
        if token.endswith("s") and len(token) > 3 and not token.endswith(("ss", "us", "is")):
            return token[:-1]
        return token
    return [singular(t) for t in tokens]


def supported(value: str, text: str) -> bool:
    """Audit matching tolerates morphology/punctuation, not missing content."""
    wanted = set(words(value)) - _CONNECTORS
    return bool(wanted) and wanted <= set(words(text))


def numbers(text: str) -> set[str]:
    return set(_NUMBER.findall(text))


def codes(text: str) -> set[str]:
    return {value.casefold() for value in _CODE.findall(text)}


def _removed_literals(text: str) -> set[str]:
    """Only the user's own negation/replacement can excuse a dropped literal."""
    atom = r"(?:[A-Za-z]{1,12}[-_]?)?\d+(?:\.\d+)?[A-Za-z0-9_-]*"
    patterns = (
        rf"\b(?:not|excluding|except|instead\s+of|rather\s+than)\s+({atom})(?!\w)",
        rf"\b(?:replace|change|remove|drop)\s+({atom})(?!\w)(?:\s+(?:with|to)\b)?",
    )
    return {v.casefold() for pattern in patterns for v in re.findall(pattern, text, re.I)}


def _positive_literal(value: str, text: str) -> bool:
    """An excluded old year may be mentioned; it must not remain the period."""
    for match in re.finditer(r"(?<!\w)" + re.escape(value) + r"(?!\w)", text, re.I):
        prefix = text[max(0, match.start()-32):match.start()]
        if not re.search(r"\b(?:not|excluding|except|instead\s+of|rather\s+than)\s*$", prefix, re.I):
            return True
    return False


def entity_ids(text: str) -> set[str]:
    # Years/aggregate counts are not person IDs. Only explicit entity labels
    # supply this independent signal; arbitrary SQL numeric literals do not.
    return {v.casefold() for v in re.findall(
        r"\b(?:employee|person|customer|applicant|record)\s*(?:code|id|number|no\.?)?\s*[:#*]*\s*([A-Za-z]*\d{3,}[A-Za-z0-9_-]*)\b", text, re.I)}


def _person_phrases(text: str) -> list[str]:
    # Anchored proper-name shapes, not arbitrary capitalized words such as
    # Division or Annual Leave. Original casing is used only to find spans.
    name = r"[A-ZÀ-Þ][^\W\d_]*(?:[.\-‑’'][^\W\d_]+)*\.?"
    phrase = rf"{name}(?:\s+{name}){{0,5}}"
    matches = re.findall(rf"({phrase})['’]s\b", text)
    matches += re.findall(rf"\b(?:Who\s+is|who\s+is|about|named|called|meant)\s+({phrase})", text)
    generic = {"employee", "company", "department", "division", "person", "customer", "applicant", "record"}
    prefixes = {"show", "list", "give", "tell", "what", "who", "how", "is", "are", "was", "were", "for", "from", "in", "and", "then"}
    result = []
    for match in matches:
        parts = match.split()
        while parts and parts[0].casefold() in prefixes:
            parts.pop(0)
        match = " ".join(parts).rstrip(".")
        if set(words(match)) - generic:
            result.append(match)
    return result


def _contains(known: list[str], identity: list[str]) -> bool:
    """Whether `identity` occurs as a contiguous run of words in `known`."""
    return bool(identity) and any(
        known[i:i + len(identity)] == identity for i in range(len(known)))


def _name_candidates(name: str, question: str) -> list[list[str]]:
    """
    The word sequences that may stand for `name` in the history.

    The full phrase always. ALSO the phrase without its first word, but only
    when the phrase starts a sentence: the first word of a sentence is
    capitalised whatever it is, so the proper-name pattern glues a leading
    command word onto the name. MEASURED (2026-11-02, ORBHRM): the follow-up
    "Can you rank his late days count compared to all other employees?" was
    rewritten correctly, twice, as "Rank Ashiqur Rahman Ashik's late days count
    …", and both rewrites were rejected because "Rank Ashiqur Rahman Ashik" is
    not in the history — the user got "which person do you mean?" for a person
    named in the previous turn. `_person_phrases` strips a fixed list of such
    words (show, list, tell, …), but no fixed list covers every verb a model
    may lead with (rank, compare, count, plot, …).

    Fabrication is still refused: the remaining words — the name itself — must
    still appear in the history, and a one-word phrase has nothing to drop.
    """
    identity = words(name)
    candidates = [identity]
    starts_sentence = re.search(
        r"(?:^|[.?!:;]\s+|\(\s*)" + re.escape(name), question.lstrip())
    if starts_sentence and len(identity) > 1:
        candidates.append(identity[1:])
    return candidates


def _unresolved_their(question: str) -> bool:
    # Require an explicit plural antecedent in the rewritten question. A fixed
    # list of business nouns rejected valid subjects such as divisions/projects.
    # This is a lexical guard, not syntactic parsing or person disambiguation.
    normalized = unicodedata.normalize("NFKC", question).casefold()
    for match in re.finditer(r"\btheir\b", normalized):
        earlier = re.findall(r"[^\W_]+", normalized[:match.start()])
        plural = any(token in {"people", "children", "men", "women"} or (
            token not in _CONNECTORS | {"has", "does", "this"}
            and words(token) != [token]) for token in earlier)
        if not plural:
            return True
    return False


def validate_question(question: str, source: str, current: str) -> None:
    if (not question or "\n" in question or "\r" in question or len(question) > 1200
            or re.search(r"```|;|</?[A-Za-z][^>]*>|^\s*(?:select|with)\b|\bselect\b.+\bfrom\b", question, re.I)):
        raise ValueError("invalid standalone question")
    if (re.search(r"\b(?:he|him|his|she|her|they|them)\b", question, re.I)
            or _unresolved_their(question)):
        raise ValueError("unresolved person reference")
    reference = source + "\n" + current
    if not numbers(question) <= numbers(reference):
        raise ValueError("unsupported numeric detail")
    if not codes(question) <= codes(reference):
        raise ValueError("unsupported literal code")
    removed = _removed_literals(current)
    if not (numbers(current) - removed) <= numbers(question):
        raise ValueError("current numeric detail dropped")
    if not (codes(current) - removed) <= codes(question):
        raise ValueError("current literal code dropped")
    for value in removed:
        if _positive_literal(value, question):
            raise ValueError("removed restriction survived in question")
    known = words(reference)
    for name in _person_phrases(question):
        if not any(_contains(known, identity) for identity in _name_candidates(name, question)):
            raise ValueError("unsupported person reference")
    # A month-only edit has an unambiguous year to retain when exactly one
    # appears in the bounded history. Do not impose a historical period on an
    # unrelated static attribute question.
    years = {v for v in numbers(source) if re.fullmatch(r"(?:19|20)\d{2}", v)}
    if (_MONTH.search(current) and not re.search(r"\b(?:19|20)\d{2}\b", current)
            and len(years) == 1 and not years <= numbers(question)
            and not re.search(r"\b(?:all|any|every)\s+years?\b", current, re.I)):
        raise ValueError("inherited year dropped from period edit")
    broadening = bool(re.search(r"\b(?:all|every)\s+(?:employees?|people|customers?|applicants?|records?)\b|\beveryone\b", current, re.I))
    person_replacement = bool(re.search(r"\b(?:meant|mean|instead)\b", current, re.I) and _person_phrases(current))
    if broadening or person_replacement:
        old_ids = entity_ids(source) - entity_ids(current)
        if any(_positive_literal(value, question) for value in old_ids):
            raise ValueError("removed entity restriction survived in question")


def removal_survived(change: dict, question: str, source: str, current: str) -> bool:
    """An audit can point to a real removal, but cannot declare one by itself."""
    old = change.get("previous_value") or ""
    quote = change.get("source_quote") or ""
    if not old or not quote or not supported(old, source) or not supported(quote, current):
        return False
    explicit = bool(re.search(r"\b(?:remove|drop|without|no longer|instead of|rather than)\b", current, re.I)
                    and supported(old, current))
    broadening = bool(re.search(r"\b(?:all|every)\s+(?:employees?|people|customers?|applicants?|records?)\b|\beveryone\b", current, re.I))
    if not (explicit or broadening):
        return False
    # Strip a generic entity prefix; employee 000041 must still be caught
    # when the candidate merely says 000041, or when its spelling changes.
    ids = entity_ids(old)
    if ids:
        return any(_positive_literal(value, question) for value in ids)
    return supported(old, question) and not re.search(r"\b(?:without|excluding|except|not)\b", question, re.I)
