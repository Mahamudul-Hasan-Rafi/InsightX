"""
app/modules/code_domains/row_generation.py
──────────────────────────────────────────
"Generate with AI" for the rows of a declared lookup table (2026-10-27).

The model is shown the table's rows and suggests, for each one, a short
annotation (what the row means) plus optional synonyms. Exactly like the
column-level "Generate with AI" (annotations/service.generate_annotations),
this module WRITES NOTHING: every suggestion streams back as an event and the
frontend shows it as an unsaved draft. The steward reviews / edits / unticks,
and only the rows they keep are saved — one by one, through the ordinary
`PUT .../rows` path, which re-reads each row live, embeds it and stores it.
That keeps a single write path (and its stale-row 409) for human and AI notes.

GOVERNANCE — the model sees STRICTLY ungoverned columns only.
  The rows are read through `data_browser.read_all_rows`, which selects
  `TableShape.matchable_columns()` = the row key + the `storable` columns,
  and `storable` is computed with NO clearance: restricted, confidential and
  PII columns are never read, whoever is asking and whichever model (local or
  cloud) is configured. The withheld column names are listed for the model
  (so it does not invent their meaning from absence) but no value of theirs
  ever leaves the target database. This is the same rule that keeps governed
  values out of the stored row snapshot and the embedded document.

BOUNDS
  * at most ROW_GENERATE_MAX rows are read per run (the run says when a table
    is larger — the steward can annotate the rest by hand or run it again
    after saving, since annotated rows are skipped unless `overwrite`);
  * rows go to the model in batches of _ROW_BATCH, each value truncated;
  * one JSON-repair retry per batch (shared `_ask_model`); a failed batch is
    reported and the run continues with the next one.

SSE events (in order):
  start     {table_name, key_kind, key_columns, columns, withheld_columns,
             rows_read, to_generate, skipped_annotated, truncated}
  row       {row_key, row_key_hash, values, annotation, synonyms, existing}
  progress  {done, total}
  warning   {message}
  done      {generated, failed_batches}
  error     {message}
"""

from __future__ import annotations

import logging
import re
from typing import Any, AsyncGenerator, Optional

from sqlalchemy import text

from app.db.session import AsyncSessionLocal
from app.modules.code_domains import data_browser, row_annotations, service
from app.modules.code_domains.schemas import MAX_ANNOTATION_CHARS, MAX_SYNONYM_CHARS, MAX_SYNONYMS

logger = logging.getLogger(__name__)

# Most rows one run will read and send to the model. A lookup table worth
# annotating row by row is usually tens to a few hundred rows; past this the
# steward should narrow it with the declared row filters.
ROW_GENERATE_MAX = 500
# Rows per model call — small enough that one reply stays well inside an
# output budget (each suggestion is a sentence plus a few synonyms).
_ROW_BATCH = 25
# Per-value truncation in the prompt; a lookup row's meaning lives in its
# codes and labels, not in long free text.
_VALUE_CHARS = 120
# How many already-saved notes are shown to the model as style examples.
_STYLE_EXAMPLES = 5

_ROW_SYSTEM_PROMPT = """You document rows of a database lookup / reference table for a data team.
For each row you are given its column values. Write what that ROW means to a business user:
- "annotation": one or two plain sentences (max 300 characters) saying what the code / value stands for
  and when it applies. Ground it in the row's own values and the column descriptions; do not invent
  facts the values do not support. If the row's meaning genuinely cannot be inferred, return an empty string.
- "synonyms": 0-5 short alternative names a person might use for this row (abbreviations, spelled-out
  forms, common business wording). Do not repeat the code itself or the label verbatim.
Never mention column names you were told are withheld, and never guess their values.
Reply with ONLY a JSON object: {"rows": {"<row id>": {"annotation": "...", "synonyms": ["..."]}}}"""


def _short(value: Any) -> str:
    """One prompt-safe value: normalised, single-line, truncated."""
    v = data_browser.norm_value(value)
    if v is None:
        return "NULL"
    v = re.sub(r"\s+", " ", v).strip()
    return v if len(v) <= _VALUE_CHARS else v[:_VALUE_CHARS] + "…"


def clean_suggestion(raw: Any) -> Optional[dict[str, Any]]:
    """
    Validate one model suggestion against the SAME limits the save endpoint
    enforces (RowAnnotationUpsert), so a draft the steward accepts unchanged
    can never be rejected at save time. Returns None when nothing usable came
    back (the row is then simply left without a draft).
    """
    if isinstance(raw, str):                       # tolerated shape: bare text
        raw = {"annotation": raw}
    if not isinstance(raw, dict):
        return None
    annotation = re.sub(r"\s+", " ", str(raw.get("annotation") or "")).strip()
    if not annotation:
        return None
    annotation = annotation[:MAX_ANNOTATION_CHARS]

    syn_raw = raw.get("synonyms")
    if isinstance(syn_raw, str):
        syn_raw = [s for s in re.split(r"[,;\n]", syn_raw)]
    synonyms: list[str] = []
    if isinstance(syn_raw, list):
        for s in syn_raw:
            s = re.sub(r"\s+", " ", str(s or "")).strip()
            if not s or len(s) > MAX_SYNONYM_CHARS:
                continue
            if s.lower() not in {x.lower() for x in synonyms}:
                synonyms.append(s)
            if len(synonyms) >= MAX_SYNONYMS:
                break
    return {"annotation": annotation, "synonyms": synonyms or None}


def reply_for_row(folded: dict[str, Any], rid: str, row_key: dict[str, Any]) -> Any:
    """
    The model's entry for one prompt row, from a reply whose keys were
    lower-cased (`folded`).

    The prompt labels rows r1, r2, ... and asks for one entry per label. When
    the table's key column is itself named like an id (IMDB's lookups:
    "r1: id=1, kind=movie"), models frequently key the reply by the row's own
    key VALUE — {"1": {...}} — instead. Measured 2026-11-29 on the six IMDB
    lookup tables: every suggestion of five of them was silently dropped
    ("generated: 0", no warning). A single-column key value identifies its
    row unambiguously, so it is accepted as a fallback; composite keys are
    not guessed.
    """
    raw = folded.get(rid)
    if raw is None and len(row_key) == 1:
        only = next(iter(row_key.values()))
        if only is not None:
            raw = folded.get(str(only).strip().lower())
    return raw


def build_row_prompt(
    *,
    table_name: str,
    schema_name: str,
    table_description: str,
    column_notes: dict[str, str],
    columns: list[str],
    types: dict[str, str],
    key_columns: list[str],
    withheld: list[str],
    examples: list[dict[str, Any]],
    batch: list[tuple[str, dict[str, Any]]],
) -> str:
    """
    The user prompt for one batch. `batch` is [(row id, row dict)]; only the
    `columns` passed in (key + storable) are ever rendered, so a governed
    value cannot reach the prompt even if the row dict carried one.
    """
    lines = [f"Table: {schema_name}.{table_name}"]
    if table_description:
        lines.append(f"Table description: {table_description[:500]}")
    lines.append("Columns:")
    for c in columns:
        key = " (row key)" if c in key_columns else ""
        note = column_notes.get(c.upper())
        lines.append(f"- {c}: {types.get(c.upper(), '')}{key}" + (f" — {note[:200]}" if note else ""))
    if withheld:
        lines.append("Withheld columns (governed; values not shown): " + ", ".join(withheld))
    if examples:
        lines.append("\nRows a person already documented (follow their style):")
        for ex in examples:
            vals = ", ".join(f"{k}={_short(v)}" for k, v in (ex.get("row_snapshot") or {}).items())
            lines.append(f"- [{vals}] -> {ex.get('annotation', '')[:200]}")
    lines.append("\nRows to document:")
    for rid, row in batch:
        upper = {k.upper(): v for k, v in row.items()}
        vals = ", ".join(f"{c}={_short(upper.get(c.upper()))}" for c in columns)
        lines.append(f"{rid}: {vals}")
    lines.append('\nReturn {"rows": {...}} with one entry per row id above.')
    return "\n".join(lines)


async def _documentation(datasource_id: str, schema_name: str, table_name: str,
                         tenant_id: str, db) -> tuple[str, dict[str, str]]:
    """The table description and per-column notes already written for this table."""
    desc = ""
    notes: dict[str, str] = {}
    try:
        row = (await db.execute(text("""
            SELECT COALESCE(NULLIF(TRIM(description), ''), business_description, '')
            FROM table_annotations
            WHERE datasource_id = CAST(:ds AS uuid) AND tenant_id = :tid
              AND schema_name = :schema AND UPPER(table_name) = UPPER(:tbl)
        """), {"ds": datasource_id, "tid": tenant_id, "schema": schema_name, "tbl": table_name})).first()
        desc = (row[0] if row else "") or ""
        for col, ann, biz in (await db.execute(text("""
            SELECT column_name, annotation, business_description
            FROM column_annotations
            WHERE datasource_id = CAST(:ds AS uuid) AND tenant_id = :tid
              AND schema_name = :schema AND UPPER(table_name) = UPPER(:tbl)
              AND is_stale = false
        """), {"ds": datasource_id, "tid": tenant_id, "schema": schema_name, "tbl": table_name})).all():
            text_ = (ann or "").strip() or (biz or "").strip()
            if text_:
                notes[str(col).upper()] = text_
    except Exception as exc:  # noqa: BLE001 — documentation is context, never required
        logger.info("Row generation: could not read documentation for %s: %s", table_name, exc)
    return desc, notes


async def generate_row_annotations(
    *,
    datasource_id: str,
    source_id: str,
    tenant_id: str,
    overwrite: bool,
    apply_filters: bool = True,
) -> AsyncGenerator[tuple[str, dict[str, Any]], None]:
    """
    Suggest an annotation for every row of one declared table (see module
    docstring). Opens its OWN session: FastAPI closes the request session as
    soon as the StreamingResponse is returned, before this generator runs.
    Writes nothing.
    """
    from app.core.llm_factory import get_chat
    from app.modules.annotations.service import _ask_model
    from app.modules.datasources.service import get_datasource_runtime_config

    async with AsyncSessionLocal() as db:
        try:
            src = await service.get_source(datasource_id, source_id, tenant_id, db)
            source = service.source_view(src)
            schema_name = source["schema_name"]
            if not apply_filters:
                source = {**source, "row_filters": [], "filter_column": None, "filter_value": None}

            config = await get_datasource_runtime_config(datasource_id, tenant_id, db)
            config["schema_name"] = schema_name
            shape = await data_browser.load_shape(config, schema_name, source, tenant_id, db)
            columns = shape.matchable_columns()            # key + strictly ungoverned
            withheld = [c for c in shape.columns if c not in columns]
            rows = await data_browser.read_all_rows(config, shape, max_rows=ROW_GENERATE_MAX + 1)
            truncated = len(rows) > ROW_GENERATE_MAX
            rows = rows[:ROW_GENERATE_MAX]

            stored = await row_annotations.list_row_annotations(source["id"], tenant_id, db)
            live_notes = {a["row_key_hash"]: a for a in stored if not a["is_stale"]}

            todo: list[tuple[dict, dict, str]] = []          # (row, key, hash)
            seen: set[str] = set()
            for r in rows:
                key = data_browser.extract_key(r, shape.key_columns)
                h = data_browser.row_key_hash(key)
                if h in seen:                                 # duplicate fingerprint rows
                    continue
                seen.add(h)
                if h in live_notes and not overwrite:
                    continue
                todo.append((r, key, h))

            yield ("start", {
                "table_name": shape.table, "key_kind": shape.key_kind, "key_columns": shape.key_columns,
                "columns": columns, "withheld_columns": withheld, "rows_read": len(rows),
                "to_generate": len(todo), "skipped_annotated": len(seen) - len(todo),
                "truncated": truncated,
            })
            if not todo:
                yield ("done", {"generated": 0, "failed_batches": 0})
                return

            table_desc, column_notes = await _documentation(
                datasource_id, schema_name, shape.table, tenant_id, db)
            examples = [a for a in stored if not a["is_stale"]][:_STYLE_EXAMPLES]
            # timeout_seconds, not timeout: get_chat() has no `timeout` keyword
            # (see its own comment on the rename), so the old spelling raised
            # TypeError and every "Generate with AI" run for lookup rows failed.
            llm = await get_chat(purpose="annotation", tenant_id=tenant_id, db=db,
                                 temperature=0.2, format="json", timeout_seconds=180)

            generated = 0
            failed = 0
            for start in range(0, len(todo), _ROW_BATCH):
                chunk = todo[start:start + _ROW_BATCH]
                ids = [f"r{start + i + 1}" for i in range(len(chunk))]
                prompt = build_row_prompt(
                    table_name=shape.table, schema_name=schema_name, table_description=table_desc,
                    column_notes=column_notes, columns=columns, types=shape.types,
                    key_columns=shape.key_columns, withheld=withheld, examples=examples,
                    batch=[(rid, r) for rid, (r, _k, _h) in zip(ids, chunk)],
                )
                try:
                    parsed = await _ask_model(llm, _ROW_SYSTEM_PROMPT, prompt)
                except Exception as exc:  # noqa: BLE001 — one bad batch must not end the run
                    failed += 1
                    logger.warning("Row generation batch failed for %s: %s", shape.table, exc)
                    yield ("warning", {"message": f"Rows {start + 1}-{start + len(chunk)}: "
                                                  f"the model reply could not be used ({type(exc).__name__})."})
                    yield ("progress", {"done": start + len(chunk), "total": len(todo)})
                    continue
                raw_rows = parsed.get("rows") if isinstance(parsed, dict) else None
                if not isinstance(raw_rows, dict):
                    raw_rows = {}
                folded = {str(k).lower(): v for k, v in raw_rows.items()}
                for rid, (r, key, h) in zip(ids, chunk):
                    cleaned = clean_suggestion(reply_for_row(folded, rid, key))
                    if cleaned is None:
                        continue
                    generated += 1
                    yield ("row", {
                        "row_key": key, "row_key_hash": h,
                        # Only the ungoverned columns — the same ones the model saw.
                        "values": data_browser.snapshot_of(r, columns),
                        "annotation": cleaned["annotation"], "synonyms": cleaned["synonyms"],
                        "existing": (live_notes.get(h) or {}).get("annotation"),
                    })
                yield ("progress", {"done": start + len(chunk), "total": len(todo)})

            yield ("done", {"generated": generated, "failed_batches": failed})
        except ValueError as exc:
            yield ("error", {"message": str(exc)})
        except Exception as exc:  # noqa: BLE001
            logger.exception("Row annotation generation failed for source %s", source_id)
            yield ("error", {"message": f"{type(exc).__name__}: {str(exc)[:200]}"})
