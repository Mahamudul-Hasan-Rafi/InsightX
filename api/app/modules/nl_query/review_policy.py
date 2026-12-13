"""Evidence-backed regeneration: model severity/confidence is not proof.

Only a small set of independently reproducible defects can authorize a retry.
Unknown interpretations and unverifiable citations remain visible but advisory.
No SQL is written or executed here, and no result bound is guessed from magnitude.
"""
from __future__ import annotations

import json
import re
from typing import Literal

import sqlglot
from sqlglot import exp
from pydantic import BaseModel, ConfigDict, Field

from app.modules.nl_query.review_evidence import current_snapshot
from app.modules.nl_query.retrieval_semantics import check_semantic_contract
from app.modules.nl_query.result_shape import check_cartesian_join
from app.modules.nl_query.context_builder import primary_keys_from_schema_context

VERSION = "review-policy-v1"


class Citation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str = Field(min_length=1, max_length=80)
    quote: str = Field(min_length=1, max_length=1600)


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=1600)
    severity: Literal["low", "medium", "high", "critical"]
    check: Literal["contract", "requested_limit", "cartesian_join", "interpretation", "result_bound"]
    citations: list[Citation] = Field(min_length=1, max_length=6)


class ReviewResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verdict: Literal["pass", "fail"]
    issues: list[str] = Field(max_length=8)
    findings: list[Finding] = Field(max_length=8)
    # Advisory comparison with the PREVIOUS user question (2026-10-29). Never a
    # finding: the previous question is not frozen generation evidence, so it
    # can never ground a citation that authorizes regeneration.
    context_note: str = Field(default="", max_length=400)


def requested_limit_issue(question, sql, engine):
    if re.search(r"\b(?:per|each)\b|\b(?:top|first|last)\s+\d+\s*(?:%|percent)", question, re.I):
        return []
    # 'last 3 months' and 'first 3 characters' are not output row limits.
    matches = re.findall(r"\btop\s+(\d+)\b|\b(?:first|last)\s+(\d+)\s+(?:rows?|records?|results?)\b", question, re.I)
    requests = [a or b for a,b in matches]
    if len(requests) != 1 or int(requests[0]) < 1:
        return []
    try:
        tree = sqlglot.parse_one(sql, dialect={"postgresql":"postgres","mssql":"tsql","delta_lakehouse":"spark"}.get(engine, engine))
        if not isinstance(tree, exp.Select):
            return []
        # Rank/ROWNUM predicates, set operations, scalar aggregates and percent/
        # ties limits need a richer proof; do not produce a false missing-cap claim.
        if any(isinstance(n, (exp.Window, exp.Subquery, exp.CTE)) for n in tree.walk()):
            return []
        if any(c.name.upper() == "ROWNUM" for c in tree.find_all(exp.Column)):
            return []
        if not tree.args.get("group") and any(isinstance(n, exp.AggFunc) for n in tree.walk()):
            return []
        limit = tree.args.get("limit")
        if limit is not None:
            if limit.args.get("limit_options"):
                return []
            value = limit.args.get("expression") or limit.args.get("count")
            if not isinstance(value, exp.Literal) or value.is_string:
                return []
            if int(value.this) <= int(requests[0]):
                return []
        return [f"The current request asks for at most {requests[0]} rows, but SQL has no proven outer row cap at that bound."]
    except Exception:
        return []


def _content(payload):
    if isinstance(payload, dict):
        return payload
    try:
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", payload.strip()).strip()
        return json.loads(text)
    except (ValueError, AttributeError, TypeError):
        return {}


def evaluate(payload, state) -> dict:
    snapshot, status = current_snapshot(state)
    result = {"version": VERSION, "snapshot_status": status, "snapshot_digest": snapshot.get("digest") if snapshot else None,
              "actionable": [], "advisory": [], "decisions": []}
    body = _content(payload)
    entries = body.get("findings") if isinstance(body, dict) else None
    entries = entries if isinstance(entries, list) else []
    sql = state.get("generated_sql") or ""
    for entry in entries[:8]:
        try:
            finding = Finding.model_validate(entry)
        except ValueError:
            result["decisions"].append({"status":"advisory", "reason":"invalid_finding"})
            continue
        reason, proof = "unsupported_interpretation", []
        if not snapshot:
            reason = status
        elif finding.severity not in {"high", "critical"}:
            reason = "not_material"
        elif not all(c.quote.strip() and c.source in snapshot["sources"] and " ".join(c.quote.split()) in
                     " ".join(snapshot["sources"][c.source]["text"].split()) for c in finding.citations):
            reason = "citation_not_grounded"
        elif not any(c.source not in {"few_shot", "known_mistakes", "history", "retry", "generation_contract"}
                     for c in finding.citations):
            reason = "historical_evidence_only"
        else:
            try:
                if finding.check == "contract":
                    proof = [issue for contract in snapshot["contracts"].values()
                             for issue in check_semantic_contract(sql, contract, snapshot["engine"])]
                elif finding.check == "requested_limit" and any(c.source == "question" for c in finding.citations):
                    proof = requested_limit_issue(snapshot["question"], sql, snapshot["engine"])
                elif finding.check == "cartesian_join":
                    issue = check_cartesian_join(sql, primary_keys=primary_keys_from_schema_context(
                        snapshot["sources"].get("schema",{}).get("text","")), engine=snapshot["engine"])
                    proof = [issue] if issue else []
                reason = "independently_verified" if proof else "no_independent_proof"
            except Exception:
                proof, reason = [], "proof_check_unavailable"
        # Feedback is the independently computed defect, never the model's
        # proposed interpretation/invented domain mapping, even on a valid check.
        target = "actionable" if proof else "advisory"
        result[target].extend(proof if proof else [finding.message])
        result["decisions"].append({"check":finding.check,"severity":finding.severity,
                                    "status":target,"reason":reason,"citations":[c.model_dump() for c in finding.citations]})
    if not entries:
        result["advisory"] = [str(v)[:1600] for v in body['issues'][:8]] if isinstance(body,dict) and isinstance(body.get("issues"),list) else []
        result["decisions"].append({"status":"advisory","reason":"no_structured_findings"})
    result["actionable"] = list(dict.fromkeys(result["actionable"]))
    return result


OUTPUT_INSTRUCTIONS = """
For each proposed defect also return findings: [{message, severity, check, citations:[{source,quote}]}].
Severity: low, medium, high, critical. check: contract, requested_limit,
cartesian_join, interpretation, result_bound. Cite exact text from frozen source
IDs (question, schema, query_rules, code_domains, resolved_terms, etc.).
High severity alone is not authority. Only independently verified material
defects can authorize regeneration. Interpretations, incomplete lookup examples,
style and surprising numbers without a verified bound are advisory. Never invent
a maximum for events/minutes by assuming a distinct-day measure. If no frozen
sources are supplied, do not fabricate citations. Keep verdict and issues too.
"""
