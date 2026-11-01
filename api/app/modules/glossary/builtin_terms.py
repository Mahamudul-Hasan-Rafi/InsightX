"""
glossary/builtin_terms.py
──────────────────────────
Code-defined, GLOBAL glossary entries — shown to every tenant on every
datasource alongside the rows in `glossary_terms`, without a database row.

Why in code rather than in the table: `glossary_terms` is per-datasource by
design (migration 010 — the same keyword can mean different things in two
systems), and nothing seeds terms. A product-level entry such as the
`@schema-exploration` mode switch must be discoverable from the chat
composer's "@" picker on EVERY datasource, must read the same everywhere, and
must not depend on an admin remembering to create it N times. A built-in
list satisfies all three with no schema change, and the picker needs no
special case because the list endpoint merges them in.

Built-ins are read-only: their ids are not UUIDs (`builtin:<keyword>`), so
every id-based endpoint (get/update/delete) rejects them as "not found", and
chat's fetch_terms_for_prompt / mark_applied skip them — they are modes, not
definitions to inject into a SQL prompt. The frontend hides edit/delete for
`is_builtin` entries.
"""
from __future__ import annotations

from datetime import datetime, timezone

BUILTIN_ID_PREFIX = "builtin:"

# Fixed timestamp so the entries are stable across restarts and sort
# deterministically beside real rows.
_EPOCH = datetime(2026, 1, 1, tzinfo=timezone.utc).isoformat()

BUILTIN_TERMS: tuple[dict, ...] = (
    {
        "keyword":     "schema-exploration",
        "long_form":   "Schema exploration mode",
        "description": (
            "Add @schema-exploration to a message to ask about the SCHEMA instead of the "
            "data: which tables and columns hold a concept, their types, keys and PII status, "
            "and how the tables relate. Answered from the data dictionary only — no query is "
            "run against the database, and only tables you already have access to are shown."
        ),
        "category":    "Mode",
    },
)


def is_builtin_id(term_id: str | None) -> bool:
    return bool(term_id) and str(term_id).startswith(BUILTIN_ID_PREFIX)


def builtin_term_dicts() -> list[dict]:
    """The built-ins in the same dict shape service._to_response_dict produces."""
    out: list[dict] = []
    for t in BUILTIN_TERMS:
        out.append({
            "id":               f"{BUILTIN_ID_PREFIX}{t['keyword']}",
            "keyword":          t["keyword"],
            "long_form":        t.get("long_form"),
            "description":      t["description"],
            "category":         t.get("category"),
            "datasource_id":    None,         # global — applies to every datasource
            "datasource_name":  None,
            "schema_name":      None,
            "applied_in_chat":  False,
            "last_applied_at":  None,
            "created_at":       _EPOCH,
            "updated_at":       _EPOCH,
            "is_builtin":       True,
        })
    return out
