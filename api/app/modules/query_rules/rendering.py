"""
app/modules/query_rules/rendering.py
────────────────────────────────────
Pure functions for query rules — no database, no LLM, no settings reads, so
every rule about validation, selection, ordering and the character budget is
unit-testable on its own (tests/test_query_rules.py).

Shared by THREE writers/readers, which is why they live here and not in the
router or a Pydantic model:
  * the API (create / PATCH after merging the stored row),
  * annotation import (app/modules/annotations/transfer_service.py),
  * generation time (table_selector -> select + render).

A "rule" here is a plain dict with the QueryRule column names
(id, title, rule_text, example_sql, scope, trigger_tables, enabled, priority).
"""

from __future__ import annotations

from typing import Any, Iterable, Optional

from app.db.models.query_rule import (
    MAX_EXAMPLE_SQL_CHARS,
    MAX_REQUIRED_TABLES,
    MAX_RULE_TEXT_CHARS,
    MAX_TITLE_CHARS,
    RULE_SCOPES,
)

# Heading of the prompt block. Fixed wording, quoted verbatim in the critic
# section and the tests. "apply every rule that bears on the question" is the
# instruction itself: a rule is guidance the model weighs, not a rewrite.
QUERY_RULES_HEADING = (
    "### DATA SOURCE RULES (written by this database's data team — "
    "apply every rule that bears on the question)"
)

# Label above an optional example SQL. "adapt, don't copy blindly" because a
# verified fragment is written for one question shape; pasting it verbatim
# into a different question is how a correct pattern produces a wrong answer.
EXAMPLE_SQL_LABEL = "Verified pattern — adapt, don't copy blindly:"

# Separator between rules inside the block. Counted in the budget.
_RULE_SEPARATOR = "\n\n"


class QueryRuleInvalid(ValueError):
    """A rule failed validation. The router maps it to HTTP 422."""


class UnknownTriggerTables(QueryRuleInvalid):
    """
    One or more trigger tables are not current tables of the scope. Carries
    the offending names so the API can list them and import can report them.
    """

    def __init__(self, names: list[str], kind: str = "trigger"):
        self.names = names
        # "trigger" or "required" — which list the unknown names came from, so
        # the 422 says which field to fix (both use the same resolver).
        self.kind = kind
        super().__init__(
            f"Unknown {kind} table(s): " + ", ".join(names)
            + ". Each must be an annotated, non-stale table of this schema."
        )


# ─────────────────────────────────────────────────────────────────────────────
# Validation
# ─────────────────────────────────────────────────────────────────────────────

def _trimmed(value: Any) -> Optional[str]:
    """Trim a text field; None and non-strings become None / str()."""
    if value is None:
        return None
    return str(value).strip()


def dedupe_names(names: Iterable[Any] | None) -> list[str]:
    """
    Trim, drop blanks, and de-duplicate case-insensitively, keeping the first
    spelling and the original order. Canonical casing is applied later by
    resolve_trigger_tables, which needs the database's table list.
    """
    seen: set[str] = set()
    out: list[str] = []
    for raw in names or []:
        name = _trimmed(raw)
        if not name:
            continue
        key = name.casefold()
        if key not in seen:
            seen.add(key)
            out.append(name)
    return out


def validate_rule_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """
    Normalise and validate one rule's user-editable fields. Returns a NEW dict
    holding exactly: title, rule_text, example_sql, scope, trigger_tables, required_tables,
    enabled, priority.

    Rules (raised as QueryRuleInvalid -> 422):
      * every text field is trimmed; a blank title or rule text is rejected;
        a blank example_sql becomes None (it is optional);
      * title ≤ 120, rule_text ≤ 2,000, example_sql ≤ 4,000 characters;
      * scope is 'always' or 'tables';
      * scope='tables' needs at least one trigger table; scope='always' must
        have none (stored as None);
      * trigger_tables are de-duplicated case-insensitively (existence and
        canonical casing are checked separately, against the database).

    PATCH calls this on the MERGED row (stored values + sent fields), so
    flipping scope without sending triggers is judged against the stored ones.
    """
    title = _trimmed(fields.get("title")) or ""
    rule_text = _trimmed(fields.get("rule_text")) or ""
    example_sql = _trimmed(fields.get("example_sql")) or None
    scope = _trimmed(fields.get("scope")) or "always"
    triggers = dedupe_names(fields.get("trigger_tables"))

    if not title:
        raise QueryRuleInvalid("Title must not be blank.")
    if not rule_text:
        raise QueryRuleInvalid("Rule text must not be blank.")
    if len(title) > MAX_TITLE_CHARS:
        raise QueryRuleInvalid(f"Title is {len(title)} characters; the limit is {MAX_TITLE_CHARS}.")
    if len(rule_text) > MAX_RULE_TEXT_CHARS:
        raise QueryRuleInvalid(f"Rule text is {len(rule_text)} characters; the limit is {MAX_RULE_TEXT_CHARS}.")
    if example_sql and len(example_sql) > MAX_EXAMPLE_SQL_CHARS:
        raise QueryRuleInvalid(
            f"Example SQL is {len(example_sql)} characters; the limit is {MAX_EXAMPLE_SQL_CHARS}.")
    if scope not in RULE_SCOPES:
        raise QueryRuleInvalid(f"Scope must be one of {', '.join(RULE_SCOPES)}.")
    if scope == "tables" and not triggers:
        raise QueryRuleInvalid("A rule scoped to tables needs at least one trigger table.")
    if scope == "always" and triggers:
        raise QueryRuleInvalid("A rule that applies always must not list trigger tables.")

    # Rule-required tables (2026-10-18, migration 0025): allowed for both
    # scopes, de-duplicated case-insensitively, at most MAX_REQUIRED_TABLES,
    # None when empty. Existence + canonical casing are checked against the
    # database by resolve_required_tables (service / import). Overlap with the
    # trigger tables is harmless and allowed.
    required = dedupe_names(fields.get("required_tables"))
    if len(required) > MAX_REQUIRED_TABLES:
        raise QueryRuleInvalid(
            f"A rule may require at most {MAX_REQUIRED_TABLES} tables; {len(required)} were given.")

    enabled = fields.get("enabled")
    priority = fields.get("priority")
    try:
        priority = 100 if priority is None else int(priority)
    except (TypeError, ValueError):
        raise QueryRuleInvalid("Priority must be a whole number.")
    return {
        "title": title,
        "rule_text": rule_text,
        "example_sql": example_sql,
        "scope": scope,
        "trigger_tables": triggers if scope == "tables" else None,
        "required_tables": required or None,
        "enabled": True if enabled is None else bool(enabled),
        "priority": priority,
    }


def resolve_trigger_tables(names: list[str] | None, known_tables: Iterable[str],
                           kind: str = "trigger") -> list[str]:
    """
    Map trigger names onto the scope's CURRENT tables (case-insensitive) and
    return them in canonical stored casing. Raises UnknownTriggerTables listing
    every name that is not current.

    `known_tables` must come from hierarchical_retrieval.current_tables() —
    the SAME definition retrieval uses (non-stale tables with a table or column
    annotation) — so a trigger accepted here is a name that can actually appear
    in `selected_tables` at generation time.
    """
    canonical = {t.casefold(): t for t in known_tables}
    resolved: list[str] = []
    unknown: list[str] = []
    for name in names or []:
        match = canonical.get(name.casefold())
        if match is None:
            unknown.append(name)
        elif match not in resolved:
            resolved.append(match)
    if unknown:
        raise UnknownTriggerTables(unknown, kind)
    return resolved


def resolve_required_tables(names: list[str] | None, known_tables: Iterable[str]) -> list[str] | None:
    """
    The same resolution for `required_tables` (2026-10-18) — one function, so
    "which names are acceptable" can never differ between the two lists.
    Returns None when the list is empty (stored as NULL).
    """
    resolved = resolve_trigger_tables(names, known_tables, kind="required")
    return resolved or None


# ─────────────────────────────────────────────────────────────────────────────
# Selection + rendering
# ─────────────────────────────────────────────────────────────────────────────

def _sort_key(rule: dict[str, Any]) -> tuple[int, str, str]:
    """Priority (lower first), then title, then id — deterministic order."""
    return (int(rule.get("priority", 100)), str(rule.get("title", "")).casefold(), str(rule.get("id", "")))


def select_applicable_rules(rules: Iterable[dict[str, Any]],
                            selected_tables: Iterable[str]) -> list[dict[str, Any]]:
    """
    Every ENABLED 'always' rule, plus every enabled 'tables' rule whose trigger
    tables intersect `selected_tables` (case-insensitive — Oracle folds
    unquoted names to upper case, PostgreSQL to lower). Ordered by priority,
    then title.

    Deterministic by design: no similarity, no model call. A rule that should
    apply but doesn't is a curation problem the data team can see and fix,
    not an embedding that happened to rank it 13th.
    """
    selected = {str(t).casefold() for t in selected_tables or []}
    out = []
    for rule in rules:
        if not rule.get("enabled", True):
            continue
        if rule.get("scope") == "always":
            out.append(rule)
        elif rule.get("scope") == "tables" and any(
                str(t).casefold() in selected for t in rule.get("trigger_tables") or []):
            out.append(rule)
    return sorted(out, key=_sort_key)


def render_rule(rule: dict[str, Any]) -> str:
    """
    One rule's text: `-- [title]`, the rule text, then (if present) the
    example SQL in a fenced block under EXAMPLE_SQL_LABEL.
    """
    lines = [f"-- [{rule.get('title', '').strip()}]", str(rule.get("rule_text", "")).strip()]
    example = (rule.get("example_sql") or "").strip()
    if example:
        lines += [EXAMPLE_SQL_LABEL, "```sql", example, "```"]
    return "\n".join(lines)


def rule_chars(rule: dict[str, Any]) -> int:
    """
    What one rule costs against the budget — its rendered length. Shown per
    rule in the Query Rules tab and summed for the tab's budget meter, so the
    number the curator sees is exactly the number the budget enforces.
    """
    return len(render_rule(rule))


def render_query_rules(rules: Iterable[dict[str, Any]], budget_chars: int) -> tuple[str, list[str], list[str]]:
    """
    Render applicable rules into the prompt block.

    Returns (text, applied_ids, dropped_ids):
      * rules are rendered in priority-then-title order (re-sorted here, so a
        caller cannot get the order wrong);
      * WHOLE RULES ONLY — a rule is fully in or fully out, because half a
        convention ("only employees inside …") is worse than none;
      * the budget counts the rendered rules and the separators between them,
        NOT the fixed heading, so the tab's meter and this function agree;
      * a rule that does not fit is dropped and the walk continues, so a later,
        shorter rule may still fit — earlier (lower-priority-number) rules are
        always considered first and therefore kept first;
      * no rules applied -> ("", [], dropped): an empty string is what keeps
        the generation and critic prompts byte-identical for a datasource
        without rules.
    """
    chunks: list[str] = []
    applied: list[str] = []
    dropped: list[str] = []
    used = 0
    for rule in sorted(rules, key=_sort_key):
        chunk = render_rule(rule)
        cost = len(chunk) + (len(_RULE_SEPARATOR) if chunks else 0)
        if used + cost > budget_chars:
            dropped.append(str(rule.get("id")))
            continue
        chunks.append(chunk)
        applied.append(str(rule.get("id")))
        used += cost
    if not chunks:
        return "", applied, dropped
    return QUERY_RULES_HEADING + "\n" + _RULE_SEPARATOR.join(chunks), applied, dropped


# ─────────────────────────────────────────────────────────────────────────────
# Rule-required tables (2026-10-18, migration 0025)
# ─────────────────────────────────────────────────────────────────────────────

def plan_required_tables(
    applied_rules: Iterable[dict[str, Any]],
    selected_tables: Iterable[str],
    allowed_tables: Optional[Iterable[str]],
    cap: int,
) -> dict[str, Any]:
    """
    Which rule-required tables to APPEND to the selection. Pure.

    WHY. Measured on six attendance questions: when a rule's table was listed
    in the prompt the model applied the rule's clause every time; when it was
    not, in 1 of 15 cases — the manifest ("ONLY use these") and rules 2/3
    forbid unlisted tables, so a rule naming an unlisted table was guidance
    the model was not allowed to follow.

    Walks the APPLIED rules in their rendered (priority) order — a rule
    dropped over the character budget contributes nothing — and for each of
    its `required_tables`:
      * skips a table already selected (case-insensitive, as retrieval does);
      * skips a table the caller may not read (`allowed_tables` None means
        unrestricted, the guards.py sentinel) -> reported as `skipped_permission`;
      * stops adding at `cap` -> the rest reported as `skipped_cap`.
    `cap <= 0` disables the feature (nothing appended, nothing reported).

    Returns {"appended": [...], "by_rule": {title: [tables]},
             "skipped_permission": [...], "skipped_cap": [...]}.
    """
    out: dict[str, Any] = {"appended": [], "by_rule": {}, "skipped_permission": [], "skipped_cap": []}
    if cap <= 0:
        return out
    taken = {str(t).casefold() for t in selected_tables or []}
    allowed = None if allowed_tables is None else {str(t).casefold() for t in allowed_tables}
    for rule in applied_rules or []:
        for table in rule.get("required_tables") or []:
            key = str(table).casefold()
            if key in taken:
                continue
            if allowed is not None and key not in allowed:
                if table not in out["skipped_permission"]:
                    out["skipped_permission"].append(table)
                continue
            if len(out["appended"]) >= cap:
                if table not in out["skipped_cap"]:
                    out["skipped_cap"].append(table)
                continue
            out["appended"].append(table)
            out["by_rule"].setdefault(str(rule.get("title", "")), []).append(table)
            taken.add(key)
    return out
