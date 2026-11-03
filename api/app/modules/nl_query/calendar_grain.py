"""Read-only proof of duplication in bounded Oracle calendar filter joins.

Only calendar generators with a literal LEVEL bound and a single projected
day are supported. Unknown SQL shapes do not justify rejecting a candidate.
The probe exposes a count, never datasource values, and uses only its tables.
"""
from __future__ import annotations

import sqlglot
import re
from sqlglot import exp

PREFIX = "Calendar grain violation:"


def calendar_join_probe(sql: str, engine: str, question: str | None = None) -> str | None:
    if engine != "oracle":
        return None
    if question is not None and not re.search(r"\b(?:scheduled|working|business|workdays|calendar)\b", question, re.I):
        return None
    try:
        tree = sqlglot.parse_one(sql, read="oracle")
        if not isinstance(tree, exp.Select) or not any(tree.find_all(exp.Sum)):
            return None
        with_ = tree.args.get("with_")
        if not with_ or with_.args.get("recursive"):
            return None
        ctes = {c.alias_or_name.casefold(): c for c in with_.expressions}
        from_ = tree.args.get("from_")
        main = from_.this if from_ else None
        if not isinstance(main, exp.Table) or main.name.casefold() not in ctes or tree.args.get("joins"):
            return None
        consumed, pending = set(), [main.name.casefold()]
        while pending:
            name = pending.pop()
            if name in consumed:
                continue
            consumed.add(name)
            body = ctes[name].this
            # A later DISTINCT/GROUP BY may deliberately restore the grain.
            # No proof is attempted through such a boundary.
            if not isinstance(body, exp.Select) or any(body.args.get(k) for k in ("distinct", "group")):
                return None
            pending.extend(t.name.casefold() for t in body.find_all(exp.Table)
                           if not t.db and t.name.casefold() in ctes)
        for candidate in with_.expressions:
            if candidate.alias_or_name.casefold() not in consumed:
                continue
            body = candidate.this
            if not isinstance(body, exp.Select) or len(body.expressions) != 1:
                continue
            day = body.expressions[0]
            day_column = day.this if isinstance(day, exp.Alias) else day
            if not isinstance(day_column, exp.Column) or not day_column.table:
                continue
            if any(body.args.get(k) for k in ("distinct", "group", "limit", "connect")) or not body.args.get("joins"):
                continue
            from_ = body.args.get("from_")
            source = from_.this if from_ else None
            if not isinstance(source, exp.Table) or source.alias_or_name.casefold() != day_column.table.casefold():
                continue
            calendar = ctes.get(source.name.casefold())
            if calendar is None or not isinstance(calendar.this, exp.Select):
                continue
            cal = calendar.this
            bound = cal.args.get("connect")
            condition = bound.args.get("connect") if bound else None
            if (not isinstance(condition, exp.LTE) or not isinstance(condition.this, exp.Column)
                    or condition.this.name.upper() != "LEVEL" or not isinstance(condition.expression, exp.Literal)
                    or condition.expression.is_string):
                continue
            count = int(condition.expression.this)
            if not 1 <= count <= 3660 or cal.args.get("joins") or len(cal.expressions) != 1:
                continue
            dummy = cal.args.get("from_")
            if not dummy or not isinstance(dummy.this, exp.Table) or dummy.this.name.upper() != "DUAL":
                continue
            if cal.expressions[0].alias_or_name.casefold() != day_column.name.casefold():
                continue
            levels = [c for c in cal.expressions[0].find_all(exp.Column) if c.name.upper() == "LEVEL"]
            if len(levels) != 1:
                continue
            parent = levels[0].parent
            linear = True
            while parent is not None and parent is not cal:
                if not isinstance(parent, (exp.Add, exp.Sub, exp.Alias, exp.Paren)):
                    linear = False
                    break
                parent = parent.parent
            if not linear:
                continue
            # Prove only a filter-only lookup join. A lookup value in the
            # projection or a grouped/distinct CTE may intentionally change grain.
            if any(n for n in body.expressions[0].find_all(exp.Window)):
                continue
            needed = {candidate.alias_or_name.casefold()}
            pending = list(needed)
            while pending:
                name = pending.pop()
                for table in ctes[name].this.find_all(exp.Table):
                    dep = table.name.casefold()
                    if not table.db and dep in ctes and dep not in needed:
                        needed.add(dep)
                        pending.append(dep)
            prefix = with_.copy()
            prefix.set("expressions", [c.copy() for c in with_.expressions if c.alias_or_name.casefold() in needed])
            # A small prefix of the original calendar is sufficient to prove
            # duplication; absence of a duplicate in this sample proves nothing.
            for c in prefix.expressions:
                if c.alias_or_name.casefold() == calendar.alias_or_name.casefold():
                    c.this.args["connect"].args["connect"].set("expression", exp.Literal.number(min(count, 31)))
            grouped = exp.select("1").from_(exp.Table(this=candidate.args["alias"].this.copy()))
            output_id = day.args["alias"] if isinstance(day, exp.Alias) else day.this
            grouped = grouped.group_by(exp.Column(this=output_id.copy())).having("COUNT(*) > 1").limit(1)
            probe = exp.select("COUNT(*) AS duplicated_day_groups").from_(grouped.subquery("grain_probe"))
            probe.set("with_", prefix)
            return probe.sql(dialect="oracle")
    except (ValueError, TypeError, AttributeError, sqlglot.errors.SqlglotError):
        return None
    return None


def duplication_feedback() -> str:
    return (PREFIX + " a read-only probe found repeated dates in a calendar CTE used by SUM. "
            "A lookup used only to filter dates multiplied the calendar rows. Preserve one row per "
            "calendar date: use EXISTS/NOT EXISTS for the lookup, or deduplicate the date set before "
            "joining the schedule and summing hours. Preserve every period and business filter.")
