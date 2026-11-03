"""
app/modules/query_rules/service.py
──────────────────────────────────
Business logic for datasource query rules. Services FLUSH; the router commits
(repo convention — see code_domains/service.py).

Errors (mapped by the router):
  QueryRuleInvalid / UnknownTriggerTables -> 422
  DuplicateRuleTitle                      -> 409
  LookupError                             -> 404
  ValueError (bad UUID)                   -> 400
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.query_rule import QueryRule
from app.modules.query_rules.rendering import (
    QueryRuleInvalid,
    UnknownTriggerTables,
    plan_required_tables,
    render_query_rules,
    resolve_required_tables,
    resolve_trigger_tables,
    rule_chars,
    select_applicable_rules,
    validate_rule_fields,
)

logger = logging.getLogger(__name__)


class DuplicateRuleTitle(ValueError):
    """Another rule in the same (datasource, tenant, schema) has this title."""


def _uuid(value: str, field: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        raise ValueError(f"Invalid {field}: {value!r}")


def rule_dict(row: QueryRule) -> dict[str, Any]:
    """ORM row -> response/rendering dict (the shape rendering.py consumes)."""
    data = {
        "id": str(row.id),
        "datasource_id": str(row.datasource_id),
        "schema_name": row.schema_name,
        "title": row.title,
        "rule_text": row.rule_text,
        "example_sql": row.example_sql,
        "scope": row.scope,
        "trigger_tables": list(row.trigger_tables or []),
        # Tables this rule's conditions need (migration 0025). Read with
        # getattr so a database without 0025 yet still lists rules.
        "required_tables": list(getattr(row, "required_tables", None) or []),
        "enabled": bool(row.enabled),
        "priority": int(row.priority if row.priority is not None else 100),
        "created_by": row.created_by,
        "updated_by": row.updated_by,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }
    data["chars"] = rule_chars(data)
    return data


async def _known_tables(datasource_id: str, schema_name: str, tenant_id: str, db: AsyncSession) -> set[str]:
    """
    The scope's current tables — the SAME definition retrieval uses, so a
    trigger accepted here can actually appear in `selected_tables`.
    Lazy import: hierarchical_retrieval pulls in the retrieval stack, which
    this CRUD module must not load at import time.
    """
    from app.modules.nl_query.hierarchical_retrieval import current_tables
    return await current_tables(str(datasource_id), schema_name, tenant_id, db)


async def _scope_rows(ds: uuid.UUID, tenant_id: str, schema_name: str, db: AsyncSession,
                      *, enabled_only: bool = False) -> list[QueryRule]:
    stmt = select(QueryRule).where(
        QueryRule.datasource_id == ds,
        QueryRule.tenant_id == tenant_id,
        QueryRule.schema_name == schema_name,
    )
    if enabled_only:
        stmt = stmt.where(QueryRule.enabled.is_(True))
    stmt = stmt.order_by(QueryRule.priority, QueryRule.title)
    return list((await db.execute(stmt)).scalars().all())


async def _check_title_free(ds: uuid.UUID, tenant_id: str, schema_name: str, title: str,
                            db: AsyncSession, exclude_id: Optional[uuid.UUID] = None) -> None:
    """Friendly 409 before the unique constraint would raise an opaque one."""
    stmt = select(QueryRule.id).where(
        QueryRule.datasource_id == ds, QueryRule.tenant_id == tenant_id,
        QueryRule.schema_name == schema_name, QueryRule.title == title,
    )
    if exclude_id is not None:
        stmt = stmt.where(QueryRule.id != exclude_id)
    if (await db.execute(stmt)).first() is not None:
        raise DuplicateRuleTitle(f"A rule titled {title!r} already exists for this schema.")


async def invalidate_rules_cache(datasource_id: str, db: AsyncSession) -> None:
    """
    A rule change alters future SQL prompts, so cached results built without
    (or with the old version of) the rule must not be served. Same two calls
    code_domains.service.invalidate_grounding_cache makes. Best-effort: the
    rule itself is already saved; a failed invalidation only means a cached
    answer may be replayed until its TTL.
    """
    try:
        from app.modules.nl_query.result_cache import bump_context_version, get_cache
        get_cache().invalidate_datasource(str(datasource_id))
        await bump_context_version(str(datasource_id), db)
    except Exception as exc:  # noqa: BLE001 — best-effort
        logger.warning("Result-cache invalidation after a query-rule change failed: %s", exc)


# ─────────────────────────────────────────────────────────────────────────────
# Read
# ─────────────────────────────────────────────────────────────────────────────

async def list_rules(datasource_id: str, tenant_id: str, schema_name: str, db: AsyncSession) -> dict[str, Any]:
    """Every rule of the scope plus the budget figures the tab displays."""
    ds = _uuid(datasource_id, "datasource_id")
    rules = [rule_dict(r) for r in await _scope_rows(ds, tenant_id, schema_name, db)]
    # Enabled 'always' rules reach EVERY prompt — the always-spent part of the
    # budget. Separators are counted as render_query_rules counts them.
    always = [r for r in rules if r["enabled"] and r["scope"] == "always"]
    always_chars = sum(r["chars"] for r in always) + 2 * max(0, len(always) - 1)
    return {
        "rules": rules,
        "budget_chars": settings.query_rules_max_chars,
        "always_chars": always_chars,
        "trigger_table_options": sorted(await _known_tables(datasource_id, schema_name, tenant_id, db)),
    }


async def load_enabled_rules(datasource_id: str, tenant_id: str, schema_name: str,
                             db: AsyncSession) -> list[dict[str, Any]]:
    """Generation-time read: the scope's enabled rules as plain dicts."""
    ds = _uuid(datasource_id, "datasource_id")
    return [rule_dict(r) for r in await _scope_rows(ds, tenant_id, schema_name, db, enabled_only=True)]


def build_rules_block(rules: list[dict[str, Any]], selected_tables: list[str],
                      budget_chars: int) -> dict[str, Any]:
    """
    Select + render — the ONE composition both generation time
    (table_selector) and the preview endpoint use, so the preview shows
    exactly what the model would receive.
    """
    applicable = select_applicable_rules(rules, selected_tables)
    text, applied_ids, dropped_ids = render_query_rules(applicable, budget_chars)
    by_id = {r["id"]: r for r in applicable}
    return {
        "block": text,
        # Each applied entry carries its rule's required_tables (2026-10-18):
        # the selection step appends them, and the critic's dependency check
        # (semantic_critic.unresolved_rule_dependencies) reads them.
        "applied": [{"id": i, "title": by_id[i]["title"],
                     "required_tables": list(by_id[i].get("required_tables") or [])}
                    for i in applied_ids],
        "dropped": [{"id": i, "title": by_id[i]["title"]} for i in dropped_ids],
    }


def compose_rules_for_selection(
    rules: list[dict[str, Any]],
    selected_tables: list[str],
    allowed_tables,
    budget_chars: int,
    max_required_tables: int,
    *,
    trigger_tables: list[str] | None = None,
    selected_rule_ids: list[str] | None = None,
) -> dict[str, Any]:
    """
    The rules block for a selection, INCLUDING rule-required tables — the one
    composition table_selector and the preview endpoint share. Pure.

    1. Select + render the applicable rules for `selected_tables`.
    2. Append the APPLIED rules' required tables (rendered order; not already
       selected; readable by the caller; capped) — plan_required_tables.
    3. If anything was appended, select + render ONCE MORE on the extended
       selection, so a rule whose trigger is a newly added table applies too.
       ONE BOUNDED PASS, no fixed-point loop: required tables of rules that
       first apply in step 3 are NOT added — that is what keeps the expansion
       predictable and the prompt bounded.

    Returns build_rules_block's keys plus "selected_tables" (extended),
    "rule_required_tables" (appended), "by_rule", "skipped_permission",
    "skipped_cap" and "added_in_second_pass" (titles).

    Generation and preview pass explicit trigger_tables: steps 1 and 3 then
    use only those question-supported roots, with no dependency cascade.
    Omitted trigger_tables retains the historical two-pass pure API behavior.
    """
    # An explicit trigger set represents question evidence, not the whole
    # context manifest. Filler and dependency tables may supply DDL without
    # activating additional business definitions of their own.
    roots = selected_tables if trigger_tables is None else trigger_tables
    if selected_rule_ids is not None:
        chosen = set(selected_rule_ids)
        rules = [dict(r) for r in rules if r.get("scope") == "always" or str(r["id"]) in chosen]
        roots = list(roots)
        for rule in rules:
            if rule.get("scope") == "tables":
                triggers = list(rule.get("trigger_tables") or [])
                roots.extend(triggers)
                # A single trigger is an authoritative source for a selected
                # definition, even when the table model missed that source.
                if len(triggers) == 1:
                    rule["required_tables"] = list(dict.fromkeys(list(rule.get("required_tables") or []) + triggers))
    built = build_rules_block(rules, roots, budget_chars)
    plan = plan_required_tables(built["applied"], selected_tables, allowed_tables, max_required_tables)
    extended = list(selected_tables) + plan["appended"]
    added_titles: list[str] = []
    if plan["appended"] and trigger_tables is None:
        first_titles = {r["title"] for r in built["applied"]}
        built = build_rules_block(rules, extended, budget_chars)
        added_titles = [r["title"] for r in built["applied"] if r["title"] not in first_titles]
    built.update(
        selected_tables=extended,
        rule_required_tables=plan["appended"],
        by_rule=plan["by_rule"],
        skipped_permission=plan["skipped_permission"],
        skipped_cap=plan["skipped_cap"],
        added_in_second_pass=added_titles,
    )
    return built


async def preview_rules(datasource_id: str, tenant_id: str, schema_name: str,
                        selected_tables: list[str], db: AsyncSession) -> dict[str, Any]:
    """
    Which rules would apply to these tables, the tables their required_tables
    would add, and the exact rendered block. The same composition as
    generation time, with NO permission filtering: the curator sees the
    curated list.
    """
    rules = await load_enabled_rules(datasource_id, tenant_id, schema_name, db)
    out = compose_rules_for_selection(rules, selected_tables, None, settings.query_rules_max_chars,
                                      settings.query_rules_max_required_tables, trigger_tables=selected_tables)
    out.update(chars=len(out["block"]), budget_chars=settings.query_rules_max_chars)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Write
# ─────────────────────────────────────────────────────────────────────────────

async def _canonical(fields: dict[str, Any], datasource_id: str, schema_name: str,
                     tenant_id: str, db: AsyncSession) -> dict[str, Any]:
    """Validate shape, then check trigger existence + canonical casing."""
    clean = validate_rule_fields(fields)
    if clean["scope"] == "tables" or clean.get("required_tables"):
        known = await _known_tables(datasource_id, schema_name, tenant_id, db)
        if clean["scope"] == "tables":
            clean["trigger_tables"] = resolve_trigger_tables(clean["trigger_tables"], known)
        # Same resolver, same "current tables" definition (2026-10-18).
        clean["required_tables"] = resolve_required_tables(clean.get("required_tables"), known)
    return clean


async def create_rule(datasource_id: str, tenant_id: str, schema_name: str, user_id: Optional[str],
                      payload, db: AsyncSession) -> dict[str, Any]:
    ds = _uuid(datasource_id, "datasource_id")
    clean = await _canonical(payload.model_dump(), datasource_id, schema_name, tenant_id, db)
    await _check_title_free(ds, tenant_id, schema_name, clean["title"], db)
    row = QueryRule(datasource_id=ds, tenant_id=tenant_id, schema_name=schema_name,
                    created_by=user_id, updated_by=user_id, **clean)
    db.add(row)
    await db.flush()
    await db.refresh(row)
    return rule_dict(row)


async def _get_row(ds: uuid.UUID, rule_id: str, tenant_id: str, schema_name: str,
                   db: AsyncSession) -> QueryRule:
    rid = _uuid(rule_id, "rule_id")
    row = (await db.execute(select(QueryRule).where(
        QueryRule.id == rid, QueryRule.datasource_id == ds,
        QueryRule.tenant_id == tenant_id, QueryRule.schema_name == schema_name,
    ))).scalar_one_or_none()
    if row is None:
        raise LookupError("Query rule not found.")
    return row


async def update_rule(datasource_id: str, tenant_id: str, schema_name: str, rule_id: str,
                      user_id: Optional[str], payload, db: AsyncSession) -> dict[str, Any]:
    """
    Presence-aware PATCH: only the fields actually sent change. The merged row
    is re-validated as a whole (scope/trigger consistency spans fields), and
    switching to scope='always' clears stored triggers unless the caller
    explicitly sent some (which the validator then rejects).
    """
    ds = _uuid(datasource_id, "datasource_id")
    row = await _get_row(ds, rule_id, tenant_id, schema_name, db)
    merged = rule_dict(row)
    sent = payload.model_dump(include=payload.model_fields_set)
    merged.update(sent)
    if sent.get("scope") == "always" and "trigger_tables" not in sent:
        merged["trigger_tables"] = None
    clean = await _canonical(merged, datasource_id, schema_name, tenant_id, db)
    if clean["title"] != row.title:
        await _check_title_free(ds, tenant_id, schema_name, clean["title"], db, exclude_id=row.id)
    for key, value in clean.items():
        setattr(row, key, value)
    row.updated_by = user_id
    await db.flush()
    await db.refresh(row)
    return rule_dict(row)


async def delete_rule(datasource_id: str, tenant_id: str, schema_name: str, rule_id: str,
                      db: AsyncSession) -> None:
    ds = _uuid(datasource_id, "datasource_id")
    row = await _get_row(ds, rule_id, tenant_id, schema_name, db)
    await db.delete(row)
    await db.flush()


__all__ = [
    "DuplicateRuleTitle", "QueryRuleInvalid", "UnknownTriggerTables",
    "list_rules", "load_enabled_rules", "build_rules_block", "preview_rules",
    "create_rule", "update_rule", "delete_rule", "invalidate_rules_cache", "rule_dict",
]
