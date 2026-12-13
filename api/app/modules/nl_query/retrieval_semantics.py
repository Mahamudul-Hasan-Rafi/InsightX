"""Resolve planner claims against live visible metadata, then check narrow facts.

A generated facet is useful search language, not a fact. Only a literal question
span plus one unambiguous metadata identity may become a semantic constraint.
No fuzzy binding, sample inference, SQL repair, or second model call occurs here.
"""
from __future__ import annotations

import json
import re
import uuid
from decimal import Decimal, InvalidOperation

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope
from sqlalchemy import text

from app.modules.nl_query.column_governance import hide_restricted_columns
from app.modules.nl_query.retrieval_plan import RetrievalPlan
from app.modules.nl_query.value_checks import check_resolved_codes

_DIALECTS = {"postgresql": "postgres", "oracle": "oracle", "mssql": "tsql", "mysql": "mysql", "delta_lakehouse": "spark"}
_AGG_WORDS = {"count": r"\b(?:count|how many|number of)\b", "sum": r"\b(?:sum|total)\b",
              "avg": r"\b(?:average|avg|mean)\b", "min": r"\b(?:minimum|min|lowest)\b",
              "max": r"\b(?:maximum|max|highest)\b"}
_OPERATORS = {"eq": r"(?:(?<![<>=!])=(?!=)|\b(?:equals?|is)\b)",
              "ne": r"(?:!=|<>|\b(?:(?:is\s+)?not equal(?:\s+to)?|excluding)\b)",
              "gt": r"(?:(?<![>])>(?!=)|\b(?:is\s+)?(?:greater than|more than|over|exceed(?:s|ed)?)\b)",
              "gte": r"(?:>=|\b(?:is\s+)?(?:at least|no less than)\b)",
              "lt": r"(?:(?<![<])<(?!=|>)|\b(?:is\s+)?(?:less than|under|below)\b)",
              "lte": r"(?:<=|\b(?:is\s+)?(?:at most|no more than)\b)",
              "in": r"\b(?:in|one of|either)\b", "between": r"\bbetween\b"}
_UNITS = {"second": ("time", Decimal(1)), "seconds": ("time", Decimal(1)),
          "minute": ("time", Decimal(60)), "minutes": ("time", Decimal(60)),
          "hour": ("time", Decimal(3600)), "hours": ("time", Decimal(3600)),
          "day": ("time", Decimal(86400)), "days": ("time", Decimal(86400)),
          "millisecond": ("time", Decimal("0.001")), "milliseconds": ("time", Decimal("0.001"))}


def _norm(value):
    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


def _phrase_in(phrase, text_value):
    phrase = _norm(phrase)
    return bool(phrase and re.search(r"(?<![\w])" + re.escape(phrase) + r"(?![\w])", _norm(text_value)))


def _identities(row):
    """Exact human-curated names, not arbitrary words from extended prose."""
    table, column, schema = row["table_name"], row["column_name"], row["schema_name"]
    return {_norm(v) for v in [column, f"{table}.{column}", f"{schema}.{table}.{column}",
                               row.get("business_description"), *(row.get("synonyms") or [])]
            if isinstance(v, str) and v.strip()}


def _explicit_operator(operator, quote):
    """Prove one quoted comparison without treating its fragments as facts.

    'No more than' contains 'more than', and 'is not equal' contains 'is'.
    The complete longest phrase has authority over overlapping fragments.
    Multiple independent operations or uncovered negation remain advisory;
    this small matcher must not infer logical inversions from generated plans.
    """
    matches = [(match.start(), match.end(), kind)
               for kind, pattern in _OPERATORS.items()
               for match in re.finditer(pattern, quote, re.I)]
    accepted = []
    for start, end, kind in sorted(matches, key=lambda item: (-(item[1] - item[0]), item[0], item[2])):
        if not any(start < other_end and other_start < end for other_start, other_end, _ in accepted):
            accepted.append((start, end, kind))
    for negation in re.finditer(r"\b(?:not|no|never|without)\b", quote, re.I):
        if not any(start <= negation.start() and negation.end() <= end for start, end, _ in accepted):
            return False
    return {kind for _, _, kind in accepted} == {operator}


def _supported_details(requirement, row):
    """Derive a check only when the quote states its operation and literals."""
    quote = requirement.source_quote
    data = requirement.model_dump(mode="json", exclude_none=True)
    if requirement.kind == "dimension":
        if not re.search(r"\b(?:by|per|for each)\b", quote, re.I):
            return None, "dimension_not_explicit"
    if requirement.kind == "measure":
        if not requirement.aggregation or not re.search(_AGG_WORDS[requirement.aggregation], quote, re.I):
            return None, "aggregation_not_explicit"
        if requirement.distinct and not re.search(r"\b(?:distinct|unique)\b", quote, re.I):
            return None, "distinct_not_explicit"
    if requirement.kind in {"filter", "temporal", "unit"}:
        operator, value = requirement.operator, requirement.value
        if operator is None or value is None or isinstance(value, bool):
            return None, "predicate_not_explicit"
        values = value if isinstance(value, list) else [value]
        if any(isinstance(v, bool) or not _phrase_in(str(v), quote) for v in values):
            return None, "literal_not_in_quote"
        if operator in {"year", "month"}:
            if requirement.kind != "temporal" or not isinstance(value, int):
                return None, "invalid_calendar_constraint"
            if operator == "year" and not 1000 <= value <= 9999:
                return None, "invalid_calendar_constraint"
            if operator == "month" and not 1 <= value <= 12:
                return None, "invalid_calendar_constraint"
            # Bare numbers are insufficient evidence for a month; they may be
            # an employee or department code. A year needs an explicit year or
            # a temporal preposition, and the live column must be temporal.
            if (operator == "month" and not re.search(r"\bmonth\b", quote, re.I)) or (
                    operator == "year" and (re.search(r"\bmonth\b", quote, re.I)
                        or not re.search(r"\b(?:year|during|in)\b", quote, re.I))):
                return None, "calendar_context_not_explicit"
            # Relative durations such as 'start date in 3 days' describe no
            # calendar month. Negated/calendar-arithmetic wording is likewise
            # outside the narrow literal equality this checker can establish.
            if re.search(r"\b(?:not|no|never|without|next|last|ago|before|after)\b", quote, re.I):
                return None, "calendar_context_not_explicit"
            if re.search(r"\b\d+\s+(?:milliseconds?|seconds?|minutes?|hours?|days?|months?|years?)\b", quote, re.I):
                return None, "calendar_context_not_explicit"
            dtype = _norm(row.get("data_type"))
            if not row.get("temporal_role") and not any(x in dtype for x in ("date", "time")):
                return None, "column_not_temporal"
        elif not _explicit_operator(operator, quote):
            return None, "operator_not_in_quote"
        if operator == "in" and not isinstance(value, list):
            return None, "in_requires_values"
        if operator == "between" and (not isinstance(value, list) or len(value) != 2):
            return None, "between_requires_two_values"
        if operator not in {"in", "between"} and isinstance(value, list):
            return None, "scalar_predicate_required"
        # A number with an explicit time unit is not safely interpreted as a
        # unitless filter. Avoid conflicting hard constraints when a planner
        # emits both a filter and a unit requirement for the same phrase.
        if requirement.kind == "filter" and not requirement.unit and any(
                _phrase_in(unit, quote) for unit in _UNITS):
            return None, "unit_requires_grounding"
        if requirement.kind == "unit" or requirement.unit:
            if not requirement.unit or not _phrase_in(requirement.unit, quote) or not row.get("unit"):
                return None, "unit_not_grounded"
            query_unit, column_unit = _norm(requirement.unit), _norm(row["unit"])
            if query_unit == column_unit:
                expected = value
            elif query_unit in _UNITS and column_unit in _UNITS and not isinstance(value, (str, list)):
                expected = str(Decimal(str(value)) * _UNITS[query_unit][1] / _UNITS[column_unit][1])
            else:
                return None, "unit_conversion_unknown"
            data["value"] = expected
            data["column_unit"] = row["unit"]
    return data, None


async def resolve_semantic_requirements(plan, question, datasource_id, schema_name, tenant_id, db, *,
                                        allowed_tables=None, clearance=None, selected_tables=None,
                                        resolved_terms=None):
    """Authorized scoped bindings and explicit unresolved claims, JSON-safe.

    selected_tables annotates presence rather than narrowing the source search;
    a missing but permitted uniquely bound object can inform sufficiency retry.
    """
    result = {"version": 1, "bindings": [], "unresolved": [], "resolved_terms": []}
    if plan is None:
        return result
    try:
        plan = plan if isinstance(plan, RetrievalPlan) else RetrievalPlan.model_validate(plan)
    except Exception:
        result["unresolved"].append({"reason": "invalid_plan"})
        return result
    if not plan.semantic_requirements:
        return result
    params = {"ds": str(uuid.UUID(str(datasource_id))), "schema": schema_name,
              "tenant": tenant_id, "hide_restricted": hide_restricted_columns(clearance)}
    scope = ""
    if allowed_tables is not None:
        params["allowed"] = list(allowed_tables)
        scope = " AND c.table_name=ANY(:allowed)"
    rows = (await db.execute(text("""
        SELECT c.schema_name,c.table_name,c.column_name,c.business_description,c.synonyms,
               c.unit,c.temporal_role,c.data_type
        FROM column_annotations c
        WHERE c.datasource_id=:ds AND c.tenant_id=:tenant AND c.schema_name=:schema
          AND NOT coalesce(c.is_stale,false)
          AND (:hide_restricted=false OR lower(coalesce(c.sensitivity_tag,'')) <> 'restricted')
          AND NOT EXISTS (SELECT 1 FROM table_annotations t
            WHERE t.datasource_id=c.datasource_id AND t.tenant_id=c.tenant_id
              AND t.schema_name=c.schema_name AND t.table_name=c.table_name AND t.is_stale)
        """ + scope), params)).mappings().all()
    selected = {_norm(t) for t in selected_tables} if selected_tables is not None else None
    identities = [(dict(row), _identities(row)) for row in rows]
    for requirement in plan.semantic_requirements:
        evidence = {"kind": requirement.kind, "target": requirement.target,
                    "source_quote": requirement.source_quote}
        if not _phrase_in(requirement.source_quote, question) or not _phrase_in(requirement.target, requirement.source_quote):
            result["unresolved"].append({**evidence, "reason": "unsupported_utterance_span"})
            continue
        if requirement.kind == "lookup":
            # Only existing resolver bindings have authority to supply codes.
            # Every referenced column is checked against the current scope.
            terms = [term for term in (resolved_terms or [])
                     if _norm(term.get("keyword")) == _norm(requirement.target)]
            for term in terms:
                columns = {term.get("code_column"), term.get("discriminator")}
                visible = {r["column_name"] for r, _ in identities
                           if _norm(r["table_name"]) == _norm(term.get("table"))}
                if columns <= visible and term.get("codes"):
                    result["resolved_terms"].append(dict(term))
                    result["bindings"].append({**evidence, "table": term["table"],
                        "column": term["code_column"], "schema": schema_name,
                        "validated": True, "selected": selected is None or _norm(term["table"]) in selected})
                    break
            else:
                result["unresolved"].append({**evidence, "reason": "lookup_binding_unresolved"})
            continue
        matches = [row for row, names in identities if _norm(requirement.target) in names]
        if len(matches) != 1:
            result["unresolved"].append({**evidence, "reason": "ambiguous_identity" if matches else "identity_unresolved"})
            continue
        row = matches[0]
        details, reason = _supported_details(requirement, row)
        if reason:
            result["unresolved"].append({**evidence, "reason": reason})
            continue
        result["bindings"].append({**details, "table": row["table_name"],
            "column": row["column_name"], "schema": row["schema_name"], "validated": True,
            "selected": selected is None or _norm(row["table_name"]) in selected})
    return result


def _matches_column(column, binding, scope):
    if not isinstance(column, exp.Column) or _norm(column.name) != _norm(binding.get("column")):
        return False
    sources = scope.sources
    if column.table:
        source = next((value for alias, value in sources.items() if _norm(alias) == _norm(column.table)), None)
    else:
        # Unqualified references in multi-source queries are not sufficiently
        # certain for a deterministic finding without full type resolution.
        source = next(iter(sources.values())) if len(sources) == 1 else None
    return (isinstance(source, exp.Table) and _norm(source.name) == _norm(binding.get("table"))
            and (not source.db or _norm(source.db) == _norm(binding.get("schema"))))


def _literal_value(node):
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal):
        return "-" + node.this.this
    return node.this if isinstance(node, exp.Literal) else None


def _same_literal(actual, wanted):
    if actual is None:
        return False
    if isinstance(wanted, (int, float)) or (isinstance(wanted, str) and re.fullmatch(r"-?\d+(?:\.\d+)?", wanted)):
        try:
            return Decimal(str(actual)) == Decimal(str(wanted))
        except InvalidOperation:
            return False
    return str(actual) == str(wanted)


def _predicate_satisfied(node, binding, scope):
    operator, value = binding.get("operator"), binding.get("value")
    types = {"eq": exp.EQ, "ne": exp.NEQ, "gt": exp.GT, "gte": exp.GTE, "lt": exp.LT, "lte": exp.LTE}
    reverse = {"eq": exp.EQ, "ne": exp.NEQ, "gt": exp.LT, "gte": exp.LTE, "lt": exp.GT, "lte": exp.GTE}
    if operator == "eq" and isinstance(node, exp.In) and len(node.expressions) == 1:
        return _matches_column(node.this,binding,scope) and _same_literal(_literal_value(node.expressions[0]),value)
    if operator == "in" and len(value or []) == 1 and isinstance(node,exp.EQ):
        return _predicate_satisfied(node,{**binding,"operator":"eq","value":value[0]},scope)
    if operator in types:
        return ((isinstance(node, types[operator]) and _matches_column(node.this, binding, scope)
                 and _same_literal(_literal_value(node.expression), value))
                or (isinstance(node, reverse[operator]) and _matches_column(node.expression, binding, scope)
                    and _same_literal(_literal_value(node.this), value)))
    if operator == "in" and isinstance(node, exp.In) and _matches_column(node.this, binding, scope):
        literals = [_literal_value(v) for v in node.expressions]
        return len(literals) == len(value) and all(any(_same_literal(x, v) for x in literals) for v in value)
    if operator == "between" and isinstance(node, exp.Between) and _matches_column(node.this, binding, scope):
        return (_same_literal(_literal_value(node.args.get("low")), value[0])
                and _same_literal(_literal_value(node.args.get("high")), value[1]))
    if operator in {"year", "month"} and isinstance(node, exp.EQ):
        for calendar, literal in ((node.this, node.expression), (node.expression, node.this)):
            if isinstance(calendar, exp.Extract) and _norm(calendar.this.sql()) == operator:
                if _matches_column(calendar.expression, binding, scope) and _same_literal(_literal_value(literal), value):
                    return True
            if isinstance(calendar, (exp.Year, exp.Month)) and calendar.key == operator:
                if _matches_column(calendar.this, binding, scope) and _same_literal(_literal_value(literal), value):
                    return True
    return False


def _narrow_predicate(node, binding, scope):
    """Whether this predicate's column/literal meaning is proven here.

    Calendar ranges, unit arithmetic, function-wrapped columns and subqueries
    have valid equivalents this small checker cannot establish. Their presence
    makes the requirement advisory rather than producing a false rewrite.
    """
    if binding.get("operator") in {"year", "month"}:
        if not isinstance(node, exp.EQ):
            return False
        return any(isinstance(calendar, (exp.Extract, exp.Year, exp.Month))
            and any(_matches_column(c, binding, scope) for c in calendar.find_all(exp.Column))
            and _literal_value(literal) is not None
            for calendar, literal in ((node.this, node.expression), (node.expression, node.this)))
    if isinstance(node, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)):
        return any(_matches_column(c, binding, scope) and _literal_value(literal) is not None
                   for c, literal in ((node.this, node.expression), (node.expression, node.this)))
    if isinstance(node, exp.In):
        return _matches_column(node.this, binding, scope) and all(_literal_value(v) is not None for v in node.expressions)
    if isinstance(node, exp.Between):
        return (_matches_column(node.this, binding, scope)
                and _literal_value(node.args.get("low")) is not None
                and _literal_value(node.args.get("high")) is not None)
    return False


def _binding_scopes(binding, scopes):
    return [scope for scope in scopes if any(isinstance(source, exp.Table)
        and _norm(source.name) == _norm(binding.get("table"))
        and (not source.db or _norm(source.db) == _norm(binding.get("schema")))
        for source in scope.sources.values())]


def contract_for_sql(sql, contract, engine="postgresql"):
    """Expose only applicable bindings to advisory review, as the checker does.

    Retrieving a table does not make its enum a required join. For example,
    'joining date' can match a movement-document label 'joining', even when
    employee-master SQL never uses the movement table. Retain the original
    contract in state for diagnostics; do not feed that inactive binding to a
    reviewer as an unconditional requirement. CTE aliases are not base tables.
    """
    result = dict(contract or {})
    try:
        parsed = sqlglot.parse_one(sql, dialect=_DIALECTS.get(engine, "postgres"))
        scopes = list(traverse_scope(parsed)) if parsed is not None else []
    except Exception:
        scopes = []
    original = result.get("bindings") or []
    result["bindings"] = [binding for binding in original
        if binding.get("validated") and binding.get("selected", True)
        and _binding_scopes(binding, scopes)]
    result["binding_applicability"] = "Conditional on the SQL using the bound base table; not a requirement to introduce that table."
    result["inactive_binding_count"] = len(original) - len(result["bindings"])
    return result


def check_semantic_contract(sql, bindings, engine="postgresql"):
    """Issue strings only. Complex/ambiguous AST shapes fail open.

    This deliberately does not suggest rewritten SQL. All first/verification
    passes call the same function and retain the critic's existing retry budget.
    """
    if not isinstance(bindings, dict) or not bindings.get("bindings") or not sql:
        return []
    try:
        parsed = sqlglot.parse_one(sql, dialect=_DIALECTS.get(engine, "postgres"))
        scopes = list(traverse_scope(parsed)) if parsed is not None else []
    except Exception:
        return []
    issues = []
    for binding in bindings["bindings"]:
        if not binding.get("validated") or not binding.get("selected", True):
            continue
        kind, name = binding.get("kind"), binding.get("target", "requested object")
        applicable = _binding_scopes(binding, scopes)
        if not applicable or kind == "lookup":
            continue
        if any(len(scope.sources) > 1 and any(not column.table
                and _norm(column.name) == _norm(binding.get("column"))
                for column in scope.columns) for scope in applicable):
            continue  # The column's source cannot be proven without full resolution.
        if kind == "dimension":
            # Without an aggregate a dimension is merely a projection; require
            # a matching column, not an invented GROUP BY on a row listing.
            found = any(any(_matches_column(c, binding, scope) for c in scope.columns)
                        for scope in applicable)
            aggregate = any(isinstance(n, exp.AggFunc) for scope in applicable for n in scope.expression.walk())
            groups = [scope.expression.args.get("group") for scope in applicable]
            if aggregate:
                # Ordinal and projection-alias GROUP BY clauses are valid SQL;
                # defer rather than report a missing dimension because this
                # narrow checker does not expand the projection scope.
                if any(group is not None and any(isinstance(n, exp.Literal)
                        or (isinstance(n, exp.Column) and not n.table and n.name in {
                            projection.alias for projection in scope.expression.expressions if projection.alias})
                        for n in group.expressions) for scope, group in zip(applicable, groups)):
                    continue
                found = any(group is not None and any(_matches_column(c, binding, scope)
                    for c in group.find_all(exp.Column)) for scope, group in zip(applicable, groups))
            if not found:
                issues.append(f"RETRIEVAL CONTRACT – requested dimension '{name}' is missing")
        elif kind == "measure":
            wanted = binding.get("aggregation")
            found = False
            for scope in applicable:
                for aggregate in scope.expression.find_all(exp.AggFunc):
                    if aggregate.key != wanted:
                        continue
                    if binding.get("distinct") and not isinstance(aggregate.this, exp.Distinct):
                        continue
                    if any(_matches_column(c, binding, scope) for c in aggregate.find_all(exp.Column)):
                        found = True
                    elif wanted == "count" and not binding.get("distinct") and isinstance(aggregate.this, exp.Star):
                        found = True
            if not found:
                issues.append(f"RETRIEVAL CONTRACT – requested {wanted} measure '{name}' is missing")
        elif kind in {"filter", "unit", "temporal"}:
            # A conditional aggregate can constrain its measure inside CASE
            # rather than WHERE. Its equivalence is outside this narrow proof;
            # do not block a valid COUNT(CASE...) as a missing row filter.
            if any(any(_matches_column(c,binding,scope) for case in scope.expression.find_all(exp.Case)
                       for c in case.find_all(exp.Column)) for scope in applicable):
                continue
            clauses = [(scope, clause) for scope in applicable
                       for key in ("where", "having") if (clause := scope.expression.args.get(key)) is not None]
            uncertain_join = False
            for scope in applicable:
                for join in scope.expression.args.get("joins") or []:
                    on = join.args.get("on")
                    if on is None or not any(_matches_column(c, binding, scope) for c in on.find_all(exp.Column)):
                        continue
                    # An inner join's ON predicate restricts its returned rows
                    # just as WHERE does. Outer/semi/anti joins have different
                    # truth conditions: do not turn an equivalent or optional
                    # predicate into an unsupported hard "missing" diagnosis.
                    if not join.side and join.kind.upper() in {"", "INNER"}:
                        clauses.append((scope, on))
                    else:
                        uncertain_join = True
            if uncertain_join:
                continue
            # An OR or NOT can alter truth conditions in ways this narrow
            # checker does not prove. Defer those shapes to the advisory model.
            if any(any(isinstance(n, (exp.Or, exp.Not)) for n in clause.walk()) for _, clause in clauses):
                continue
            comparisons = [(scope, n) for scope, clause in clauses for n in clause.walk()
                if isinstance(n, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.In, exp.Between, exp.Like))
                and any(_matches_column(c, binding, scope) for c in n.find_all(exp.Column))]
            if any(not _narrow_predicate(n, binding, scope) for scope, n in comparisons):
                continue
            if not any(_predicate_satisfied(n, binding, scope) for scope, clause in clauses for n in clause.walk()):
                issues.append(f"RETRIEVAL CONTRACT – explicit {kind} on '{name}' is missing or uses a different literal")
    if bindings.get("resolved_terms"):
        active_lookups = {(_norm(row.get("table")), _norm(row.get("column")))
            for row in bindings["bindings"] if row.get("kind") == "lookup"
            and row.get("validated") and row.get("selected", True)}
        terms = [term for term in bindings["resolved_terms"]
                 if (_norm(term.get("table")), _norm(term.get("code_column"))) in active_lookups]
        issues.extend(check_resolved_codes(sql, terms, engine))
    return list(dict.fromkeys(issues))


def render_semantic_contract(contract, *, max_chars=6000):
    """Explicit critic context, separately bounded from the schema slice."""
    if not isinstance(contract, dict):
        return ""
    rows = [row for row in contract.get("bindings", []) if row.get("validated") and row.get("selected", True)]
    if not rows:
        return ""
    # Include complete JSON rows only; never truncate inside a binding/literal.
    accepted = []
    for row in rows[:18]:
        candidate = json.dumps(accepted + [row], ensure_ascii=False)
        if len(candidate) > max_chars:
            break
        accepted.append(row)
    if not accepted:
        return ""
    return ("\nGROUNDED RETRIEVAL SEMANTIC CONTRACT (verified question spans and current visible metadata; "
            "check requirements only, do not write SQL):\n" + json.dumps(accepted, ensure_ascii=False) + "\n")
