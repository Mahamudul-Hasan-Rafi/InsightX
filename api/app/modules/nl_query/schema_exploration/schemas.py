"""
schema_exploration/schemas.py
──────────────────────────────
The response contract of a `@schema-exploration` turn, and the looser shape
the LLM is asked to produce.

Two models on purpose:

  * `LLMOutput` is what the model writes. It is LENIENT (`extra="ignore"`,
    every field defaulted) because a model that adds an unrequested key or
    omits an optional one should not cost a repair round-trip — the
    validator rebuilds the real answer from metadata anyway and only reads
    the model's judgement (which tables, why, how they relate).

  * `SchemaExplorationResponse` is what the API returns and the frontend
    renders. It is STRICT (`extra="forbid"`) and every field is on an
    explicit allowlist — nothing on it can come from an ORM row or a model
    reply without passing through validator.py, which is how "never pass
    whole rows through" is enforced rather than merely intended.

Field notes against the brief's contract:
  * `nullable` is Optional: column_annotations.is_nullable is NULL for rows
    that were never introspected (see api/README.md), and reporting "unknown"
    is more honest than guessing a boolean.
  * `sample_values` is always [] today — InsightX stores no sample values in
    any annotation table. The field is kept so the contract and the UI need
    no change if M2 ever gains one; validator.py strips anything the model
    puts there.
  * `sensitivity_tag` is carried alongside `is_pii` because the UI already
    knows the four M2 tiers; it is read from the stored annotation only.
  * `synonyms`, `unit`, `grain`, `role` and `data_quality` (2026-10-28) are
    the structured annotation metadata and data-quality guard rails the rest
    of InsightX gained after this mode shipped. Optional with defaults, so
    every answer already stored in chat_messages.schema_exploration still
    validates and renders.
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

Relevance        = Literal["primary", "supporting"]
RelationshipType = Literal["one-to-many", "many-to-one", "one-to-one", "many-to-many", "unknown"]
EdgeSource       = Literal["declared", "inferred"]
Confidence       = Literal["high", "medium", "low"]


# ─────────────────────────────────────────────────────────────────────────────
# Final response (strict allowlist)
# ─────────────────────────────────────────────────────────────────────────────

class ColumnOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    column_name:     str
    data_type:       Optional[str]  = None
    is_primary_key:  bool           = False
    is_foreign_key:  bool           = False
    nullable:        Optional[bool] = None
    description:     Optional[str]  = None
    # ALWAYS the stored column_annotations.pii_flag — never the model's view.
    is_pii:          bool           = False
    sensitivity_tag: Optional[str]  = None
    sample_values:   list[str]      = Field(default_factory=list)
    why_relevant:    str            = ""
    # Curated structured metadata, always from the stored annotation. All
    # defaulted, so answers saved before these fields existed still validate.
    synonyms:        list[str]      = Field(default_factory=list)
    unit:            Optional[str]  = None
    # A readable sentence when the column carries a data_quality_flag
    # (masked_constant / stale / deprecated), with its coverage note.
    data_quality:    Optional[str]  = None


class TableOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    table_name:       str
    schema_name:      Optional[str] = None
    purpose:          str           = ""
    relevance:        Relevance     = "supporting"
    columns:          list[ColumnOut] = Field(default_factory=list)
    # Derived by the validator from the stored flags, so the collapsed card
    # header can say "3 PII columns" without the client re-counting.
    pii_column_count: int           = 0
    # Stored metadata (never the model's): curated synonyms, the grain ("one
    # row per employee per month"), the role (a declared lookup table, or the
    # curated semantic role) and the data-quality sentence, if flagged.
    synonyms:         list[str]     = Field(default_factory=list)
    grain:            Optional[str] = None
    role:             Optional[str] = None
    data_quality:     Optional[str] = None


class RelationshipOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_table:        str
    from_column:       str
    to_table:          str
    to_column:         str
    relationship_type: RelationshipType = "unknown"
    source:            EdgeSource       = "declared"
    explanation:       str              = ""


class JoinPathOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # ONE short business phrase: what data the join gives you ("each account
    # with the name and region of the branch that holds it"). Written by the
    # model, or — for a path only the graph walk found — built from the
    # stored table descriptions (validator.path_summary). Never the SQL.
    description: str
    path:        list[str]
    # The join condition of each hop, in path order ("ACCOUNTS.BR_CD =
    # BRANCH.BR_CD"), always taken from table_relationships — the technical
    # half, kept separate so the description can stay in plain language.
    via:         list[str] = Field(default_factory=list)
    # Other relationships that also join a hop of this path, when a table pair
    # has several with different meanings (PYEMPMAS -> PYCODMAS by category,
    # division, grade...). `via` shows the one the answer points to; the reader
    # can pick another by meaning. Defaulted, so saved answers still validate.
    alternatives: list[str] = Field(default_factory=list)


class SchemaExplorationResponse(BaseModel):
    """The validated, access-checked answer. Everything here came from metadata."""
    model_config = ConfigDict(extra="forbid")

    mode:          Literal["schema_only"] = "schema_only"
    question:      str
    summary:       str
    tables:        list[TableOut]        = Field(default_factory=list)
    relationships: list[RelationshipOut] = Field(default_factory=list)
    join_paths:    list[JoinPathOut]     = Field(default_factory=list)
    confidence:    Confidence            = "low"
    caveats:       list[str]             = Field(default_factory=list)
    # Set when the question ALSO asked for data ("show me the top 10
    # branches"): the schema part is answered, and this says why no rows are.
    live_data_note: Optional[str] = None
    # When nothing survived grounding, the best accessible candidates by name
    # so the user can refine the question instead of getting a blank.
    candidate_tables: list[str] = Field(default_factory=list)
    # Counts the validator produced — what it retrieved and what it dropped.
    # Diagnostic only; also what the tests assert on.
    stats: dict[str, int] = Field(default_factory=dict)


# ─────────────────────────────────────────────────────────────────────────────
# What the model writes (lenient)
# ─────────────────────────────────────────────────────────────────────────────

class LLMColumn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    column_name:   str = ""
    why_relevant:  str = ""
    # Accepted so a model that echoes the context back validates, then
    # DISCARDED by the validator in favour of the stored values.
    is_pii:        Optional[bool]  = None
    sample_values: list[Any]       = Field(default_factory=list)


class LLMTable(BaseModel):
    model_config = ConfigDict(extra="ignore")

    table_name: str = ""
    purpose:    str = ""
    relevance:  str = "supporting"
    columns:    list[LLMColumn] = Field(default_factory=list)


class LLMRelationship(BaseModel):
    model_config = ConfigDict(extra="ignore")

    from_table:  str = ""
    from_column: str = ""
    to_table:    str = ""
    to_column:   str = ""
    explanation: str = ""


class LLMJoinPath(BaseModel):
    model_config = ConfigDict(extra="ignore")

    description: str       = ""
    path:        list[str] = Field(default_factory=list)


class LLMOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    summary:       str                   = ""
    tables:        list[LLMTable]        = Field(default_factory=list)
    relationships: list[LLMRelationship] = Field(default_factory=list)
    join_paths:    list[LLMJoinPath]     = Field(default_factory=list)
    confidence:    str                   = "low"
    caveats:       list[str]             = Field(default_factory=list)
    # The ONE optional expansion round: tables (from the context's "related but
    # not shown" list) the model wants expanded before it answers. Honoured at
    # most once, and only for tables the caller may see.
    request_expansion: list[str] = Field(default_factory=list)


def llm_output_json_schema() -> dict[str, Any]:
    """
    JSON Schema handed to the model as its output format (Ollama `format=`,
    or OpenRouter's json_schema response_format via llm_factory). Written by
    hand rather than from LLMOutput.model_json_schema(): the generated form
    uses `$ref`/`$defs`, which not every provider's constrained decoder
    accepts, and a flat inline schema is what the intent classifier already
    proved works on this deployment's models.
    """
    column = {
        "type": "object",
        "properties": {
            "column_name":  {"type": "string"},
            "why_relevant": {"type": "string"},
        },
        "required": ["column_name", "why_relevant"],
    }
    table = {
        "type": "object",
        "properties": {
            "table_name": {"type": "string"},
            "purpose":    {"type": "string"},
            "relevance":  {"type": "string", "enum": ["primary", "supporting"]},
            "columns":    {"type": "array", "items": column},
        },
        "required": ["table_name", "purpose", "relevance", "columns"],
    }
    relationship = {
        "type": "object",
        "properties": {
            "from_table":  {"type": "string"},
            "from_column": {"type": "string"},
            "to_table":    {"type": "string"},
            "to_column":   {"type": "string"},
            "explanation": {"type": "string"},
        },
        "required": ["from_table", "from_column", "to_table", "to_column", "explanation"],
    }
    join_path = {
        "type": "object",
        "properties": {
            "description": {"type": "string"},
            "path":        {"type": "array", "items": {"type": "string"}},
        },
        "required": ["description", "path"],
    }
    return {
        "type": "object",
        "properties": {
            "summary":           {"type": "string"},
            "tables":            {"type": "array", "items": table},
            "relationships":     {"type": "array", "items": relationship},
            "join_paths":        {"type": "array", "items": join_path},
            "confidence":        {"type": "string", "enum": ["high", "medium", "low"]},
            "caveats":           {"type": "array", "items": {"type": "string"}},
            "request_expansion": {"type": "array", "items": {"type": "string"}},
        },
        "required": [
            "summary", "tables", "relationships", "join_paths",
            "confidence", "caveats", "request_expansion",
        ],
    }
