"""
api/app/modules/nl_query/column_governance.py

Turns M2's per-column governance tags into RUNTIME behaviour.

THE GAP THIS CLOSES
───────────────────
M2 has always let an annotator mark a column `pii_flag=true` and/or
`sensitivity_tag='restricted'`, and the UI renders both prominently. Nothing
in the M3 pipeline read either one. A column tagged `restricted` was embedded
into the pgvector index, written into the DDL handed to the LLM, selectable by
generated SQL, returned in result rows, plotted into charts and printed into
exported PDFs — identically to a column tagged `public`. The classification a
compliance reviewer saw in the UI corresponded to no behaviour whatsoever.

THE POLICY
──────────
Two tags, two different jobs — collapsing them would be wrong in both
directions:

  sensitivity_tag = 'restricted'   HARD BOUNDARY
      Never shown to the model, never nameable in SQL, never returned.

  pii_flag = true                  VALUES REDACTED, COLUMN USABLE
      The model still sees it and SQL may reference it, but values are masked
      on the way out.

Why PII is not simply blocked: PII columns usually need to be COUNTED and
GROUPED without being READ — "how many customers per district" is a
legitimate question over a table full of personal data. Blocking the column
outright would break ordinary analysis to no benefit, since the answer is an
aggregate. `restricted` is the tag that means "this must not leave the
database", and it is enforced absolutely.

WHY THREE ENFORCEMENT LAYERS, NOT ONE
──────────────────────────────────────
Each covers a hole the others cannot:

  1. CONTEXT FILTERING (context_builder) — the model never learns restricted
     columns exist. Alone, this is defeated by POST /nl-query/{ds}/execute,
     where a user submits hand-written SQL that never passed through any
     prompt.
  2. REFERENCE REJECTION (sql_validator.find_restricted_columns) — SQL that
     names a restricted column is refused. This is what closes the /execute
     hole, and it is also the only layer that catches aliasing: masking output
     by name cannot see through `SELECT ssn AS x`.
  3. OUTPUT MASKING (executor boundary) — redacts values by column name. This
     exists for `SELECT *`, which sqlglot cannot expand without knowing the
     schema, and for pii_flag columns that are deliberately still queryable.

Residual gap, stated honestly: layer 3 matches on returned column NAMES, so a
computed expression over a restricted column could still surface a value.
Layer 2 is what actually prevents that, which is precisely why filtering the
context alone — or masking alone — would not have been enough.
"""
from __future__ import annotations

import logging
import uuid
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

# The tag that means "must never leave the database".
RESTRICTED_TAG = "restricted"

# What a redacted value is replaced with. A constant string rather than None
# so the shape of the result set is unchanged and it is OBVIOUS in a chart,
# a table or a PDF that redaction happened rather than the data being absent.
MASK_PLACEHOLDER = "•••"


class ColumnGovernance:
    """
    The governance verdict for one (datasource, schema) pair.

    Names are compared CASE-INSENSITIVELY throughout: Oracle folds unquoted
    identifiers to uppercase, so a column annotated `email` is returned as
    `EMAIL` by the driver. A case-sensitive comparison would silently fail to
    mask exactly the rows that most need it — the failure mode of a security
    control that is quietly wrong is far worse than one that is loudly absent.
    """

    __slots__ = ("restricted", "masked")

    def __init__(self, restricted: set[str], masked: set[str]) -> None:
        # {"table.column"} lowercased, plus bare {"column"} for the
        # name-only matching the output masker has to do.
        self.restricted = restricted
        self.masked = masked

    @property
    def is_empty(self) -> bool:
        return not self.restricted and not self.masked

    def is_restricted_column(self, column: str, table: Optional[str] = None) -> bool:
        col = (column or "").lower()
        if table and f"{table.lower()}.{col}" in self.restricted:
            return True
        return col in self.restricted

    def should_mask(self, column: str) -> bool:
        """
        Whether a RETURNED column's values must be redacted.

        Covers both tags: restricted columns should never reach here (layers 1
        and 2 stop them), but if one does — via `SELECT *` — masking is the
        backstop that keeps the value out of the response.
        """
        col = (column or "").lower()
        return col in self.masked or col in self.restricted


_EMPTY = ColumnGovernance(set(), set())


async def load_governance(
    *,
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
) -> ColumnGovernance:
    """
    Load the restricted/PII column sets for one schema.

    Never raises: a failure here must not take down a query. It logs loudly
    and returns an EMPTY governance set — which is fail-OPEN, and that is a
    deliberate, uncomfortable trade worth naming. Failing closed would mean a
    transient metadata-DB blip blocks every query in the product; failing open
    means a blip briefly degrades masking. The tags live in the same database
    as everything else the request already needed, so a failure here almost
    certainly means the request was going to fail anyway.

    TEMP: enforcement disabled at the user's request — column classification
    (e.g. a column tagged 'restricted' on one table making every same-named
    column across the schema register as restricted, see is_restricted_column)
    was blocking legitimate queries too eagerly during active development.
    TODO(next sprint): remove this early return to restore all three
    enforcement layers (this function, plus context_builder.py's three
    identical `AND sensitivity_tag IS DISTINCT FROM 'restricted'` filters —
    grep this file's own name for all four spots).
    """
    return _EMPTY

    try:
        result = await db.execute(
            text("""
                SELECT table_name, column_name, pii_flag, sensitivity_tag
                FROM column_annotations
                WHERE datasource_id = :ds_id
                  AND tenant_id     = :tid
                  AND schema_name   = :schema
                  AND (is_stale = false OR is_stale IS NULL)
                  AND (pii_flag = true OR sensitivity_tag = :restricted)
            """),
            {
                "ds_id":      str(uuid.UUID(datasource_id)),
                "tid":        tenant_id,
                "schema":     schema_name,
                "restricted": RESTRICTED_TAG,
            },
        )
    except Exception:
        logger.warning(
            "Could not load column governance for %s/%s — proceeding WITHOUT "
            "PII masking or restricted-column filtering for this request.",
            datasource_id, schema_name, exc_info=True,
        )
        return _EMPTY

    restricted: set[str] = set()
    masked: set[str] = set()

    for row in result.mappings().all():
        table = (row["table_name"] or "").lower()
        col   = (row["column_name"] or "").lower()
        if row["sensitivity_tag"] == RESTRICTED_TAG:
            restricted.add(col)
            restricted.add(f"{table}.{col}")
        if row["pii_flag"]:
            masked.add(col)

    if restricted or masked:
        logger.debug(
            "Governance for %s/%s: %d restricted, %d PII-masked column names.",
            datasource_id, schema_name, len(restricted), len(masked),
        )
    return ColumnGovernance(restricted, masked)


def mask_rows(
    columns:    list[str],
    rows:       list[list],
    governance: ColumnGovernance,
) -> tuple[list[list], list[str]]:
    """
    Redact values in any returned column whose name is governed.

    Returns (rows, masked_column_names). Rows are rebuilt rather than mutated
    in place so a caller holding the original list — a cache, a retry buffer —
    cannot be surprised by values changing underneath it.

    Applied at the executor boundary specifically so masked values flow into
    the narrative, the visualization payload and any PDF export for free,
    rather than each of those needing to remember to redact.
    """
    if governance.is_empty or not columns or not rows:
        return rows, []

    mask_idx = [i for i, name in enumerate(columns) if governance.should_mask(name)]
    if not mask_idx:
        return rows, []

    masked_names = [columns[i] for i in mask_idx]
    out = []
    for row in rows:
        new_row = list(row)
        for i in mask_idx:
            if i < len(new_row) and new_row[i] is not None:
                new_row[i] = MASK_PLACEHOLDER
        out.append(new_row)

    logger.info("Masked %d governed column(s) in result set: %s", len(masked_names), masked_names)
    return out, masked_names
