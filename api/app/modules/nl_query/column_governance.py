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

THE POLICY — TWO LEVELS, PLUS AN ORTHOGONAL PII FLAG
────────────────────────────────────────────────────
`sensitivity_tag` is a ladder; `pii_flag` is a separate axis crossing it.

  unset                           NO ENFORCEMENT
      'public' and 'internal' used to sit here too. Both behaved exactly like
      an unset tag, so they were removed on 2026-11-02 (migration 0033 turned
      every such tag into NULL); a column now either needs a role or does not.

  'confidential'                  VALUES REDACTED, COLUMN USABLE
      The model sees it and SQL may reference it — filter, join, GROUP BY,
      aggregate — but values are masked on the way out.

  'restricted'                    HARD BOUNDARY
      Never shown to the model, never nameable in SQL, never returned.

  pii_flag = true                 FORCES AT LEAST 'confidential'
      Independent of the tier. A column can be confidential business data
      without being personal, and personal without carrying any tag at all,
      so this masks values whatever the tag says.

Why `confidential` masks rather than blocks: sensitive columns usually need to
be COUNTED and GROUPED without being READ — "how many customers per district"
is a legitimate question over a table full of personal data. Blocking outright
would break ordinary analysis to no benefit, since the answer is an aggregate.
`restricted` is the tag that means "this must not leave the database".

CLEARANCE
─────────
Two per-datasource Keycloak roles lift the two boundaries per caller —
`{ds}:column:confidential:read` and `{ds}:column:restricted:read`. Each unlocks
its own level completely; `insightx-admin` holds both. See
app/core/clearance.py.

WHY THREE ENFORCEMENT LAYERS, NOT ONE
──────────────────────────────────────
Each covers a hole the others cannot:

  1. CONTEXT FILTERING (context_builder) — the model never learns restricted
     columns exist. Alone, this is defeated by POST /nl-query/{ds}/execute,
     where a user submits hand-written SQL that never passed through any
     prompt.
  2. REFERENCE REJECTION (sql_validator.find_restricted_columns) — SQL that
     names a restricted column is refused. This is what closes the /execute
     hole, and it is the only layer that survives aliasing.
  3. OUTPUT MASKING (executor boundary) — redacts values. This exists for
     `SELECT *`, which sqlglot cannot expand without knowing the schema, and
     for confidential/PII columns that are deliberately still queryable.

MATCHING IS TABLE-QUALIFIED, AND THAT IS THE WHOLE HISTORY OF THIS MODULE
────────────────────────────────────────────────────────────────────────
The first version kept restricted/masked column names in a flat set that
included the BARE name alongside `table.column`, and fell back to the bare set
when the table was unknown. So tagging `applicant.name` restricted made `name`
restricted across the entire schema — measured on the EKYC datasource, that hit
10 tables including `country.name`, `district.name` and `role.name`. The same
happened to `PYEMPNAM` across 5 HR tables.

Enforcement was switched off wholesale because of it (an unconditional
`return _EMPTY` here plus three commented-out SQL clauses in context_builder),
and stayed off, silently, with the UI still presenting four tiers as though
they meant something. So: the sets are now keyed by table, `is_restricted_column`
refuses to guess when the table is unknown, and resolving the table is the
CALLER's job — sql_validator does it from the query's own AST.

Output masking keeps a narrow bare-name fallback, on purpose and only as the
last rung of a ladder (see mask_rows). Its failure direction is the opposite of
blocking's: an over-masked cell degrades one answer, an over-blocked query
returns nothing, and a leaked value cannot be taken back.

Residual gap, stated honestly: a value surfaced through a subquery alias that
sqlglot cannot resolve may escape masking. For `restricted` columns layer 2
already refused the query; for `confidential` it is a real, small exposure.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clearance import Clearance
from app.core.config import settings

logger = logging.getLogger(__name__)

# The two values of the CHECK constraint on column_annotations.sensitivity_tag,
# with behaviour attached. Named constants rather than literals so a typo is
# an ImportError instead of a silently ungoverned column.
TIER_CONFIDENTIAL = "confidential"
TIER_RESTRICTED = "restricted"

# Kept under its original name: sql_validator, the executor's error messages and
# the docs all refer to it.
RESTRICTED_TAG = TIER_RESTRICTED

# What a redacted value is replaced with. A constant string rather than None
# so the shape of the result set is unchanged and it is OBVIOUS in a chart,
# a table or a PDF that redaction happened rather than the data being absent.
MASK_PLACEHOLDER = "•••"


class ColumnGovernance:
    """
    The governance verdict for one (datasource, schema) pair, for one caller.

    Both maps are TABLE-QUALIFIED — `{"applicant": {"name", "nid"}}` — because
    the flat bare-name version this replaced made one tagged column govern every
    same-named column in the schema. See the module docstring.

    Names are compared CASE-INSENSITIVELY throughout, keys and members alike:
    Oracle folds unquoted identifiers to uppercase, so a column annotated
    `email` on table `user` comes back from the driver as `EMAIL` on `USER`. A
    case-sensitive comparison would silently fail to mask exactly the rows that
    most need it — a security control that is quietly wrong is far worse than
    one that is loudly absent.
    """

    __slots__ = ("restricted", "masked", "_restricted_any", "_masked_any")

    def __init__(
        self,
        restricted: dict[str, frozenset[str]],
        masked: dict[str, frozenset[str]],
    ) -> None:
        self.restricted = restricted
        self.masked = masked
        # Bare-name projections, built once. Used ONLY by the last rung of
        # mask_rows' ladder, when the SQL could not be parsed at all and there
        # is no table to qualify with. Never consulted for blocking.
        self._restricted_any: frozenset[str] = frozenset(
            c for cols in restricted.values() for c in cols
        )
        self._masked_any: frozenset[str] = frozenset(
            c for cols in masked.values() for c in cols
        )

    @property
    def is_empty(self) -> bool:
        return not self.restricted and not self.masked

    def is_restricted_column(self, column: str, table: Optional[str] = None) -> bool:
        """
        STRICT. An unknown table returns False, deliberately.

        Resolving which table an unqualified column belongs to is
        find_restricted_columns' job — it has the query's AST and can enumerate
        the tables that query actually reads. Guessing here, by falling back to
        a schema-wide bare-name set, is precisely what made `applicant.name`
        restrict `country.name` and got the whole feature disabled.
        """
        if not table:
            return False
        return (column or "").lower() in self.restricted.get(table.lower(), frozenset())

    def should_mask(self, column: str, table: Optional[str] = None) -> bool:
        """
        Whether a RETURNED column's values must be redacted.

        Table-qualified when the binding is known. Falls back to the schema-wide
        bare-name projection only when it is not — which mask_rows reaches only
        after the AST has failed to bind the column at all. Restricted columns
        are included as a backstop: layers 1 and 2 should have stopped them, but
        `SELECT *` can surface one that sqlglot never saw.
        """
        col = (column or "").lower()
        if table:
            t = table.lower()
            return (
                col in self.masked.get(t, frozenset())
                or col in self.restricted.get(t, frozenset())
            )
        return col in self._masked_any or col in self._restricted_any

    def origin_should_mask(self, table: str, column: Optional[str]) -> bool:
        """
        Whether a value ORIGINATING from (table, column) must be redacted —
        the origin-based check sql_validator.map_output_origins feeds.

        `column=None` means "some column of this table, unknown which" (a `*`
        inside a CTE, an expression that could not be bound): masked when the
        table has ANY governed column. Over-masks on doubt, the module's rule.
        """
        t = (table or "").lower()
        if column is None:
            return bool(self.masked.get(t)) or bool(self.restricted.get(t))
        return self.should_mask(column, table)


_EMPTY = ColumnGovernance({}, {})


def build_governance(
    rows: list[dict],
    clearance: Optional[Clearance] = None,
) -> ColumnGovernance:
    """
    Pure policy: annotation rows + the caller's clearance -> what is governed.

    Split out from load_governance so the entire four-tier policy is testable
    without a database. There were no tests at all when this feature silently
    stopped working, which is the main reason it stayed broken.

    Each row needs `table_name`, `column_name`, `pii_flag`, `sensitivity_tag`.
    """
    cl = clearance or Clearance.none()
    restricted: dict[str, set[str]] = {}
    masked: dict[str, set[str]] = {}

    for row in rows:
        table = (row.get("table_name") or "").lower()
        col = (row.get("column_name") or "").lower()
        if not table or not col:
            continue
        tag = (row.get("sensitivity_tag") or "").lower()
        pii = bool(row.get("pii_flag"))

        # public / internal / unset contribute nothing, by design.
        is_restricted = tag == TIER_RESTRICTED
        is_confidential = tag == TIER_CONFIDENTIAL

        if is_restricted:
            # A restricted column is governed by the restricted role ALONE
            # (2026-11-01): without it the column is hidden and refused, and
            # also masked as a backstop for `SELECT *`; with it the column is
            # fully readable — including when it is PII-flagged as well, since
            # restricted is the higher level.
            if not cl.restricted:
                restricted.setdefault(table, set()).add(col)
                masked.setdefault(table, set()).add(col)
            continue

        # pii_flag is orthogonal to the tier and forces at-least-confidential
        # treatment whatever the tag says — including no tag at all.
        if (is_confidential or pii) and not cl.confidential:
            masked.setdefault(table, set()).add(col)

    return ColumnGovernance(
        {t: frozenset(c) for t, c in restricted.items()},
        {t: frozenset(c) for t, c in masked.items()},
    )


def hide_restricted_columns(clearance: Optional[Clearance] = None) -> bool:
    """
    THE single decision for layer 1: should the SQL that builds the model's
    context exclude restricted columns?

    Layer 1 is a set of SQL predicates evaluated before any ColumnGovernance
    object exists, so it cannot read one — hence a separate entry point rather
    than a field. Both this and load_governance() read the kill switch, and
    they are the only two places that do, so a future layer cannot forget it
    without also bypassing both.
    """
    if not settings.column_governance_enabled:
        return False
    return not (clearance and clearance.restricted)



def restricted_refusal_message(labels: list[str]) -> str:
    """
    The one message a caller sees when a query names a restricted column they
    are not cleared for. Product wording (2026-11-02), e.g.:
      "This question needs data you aren't cleared to see (blood group).
       Ask your administrator for access."
    """
    shown = ", ".join(labels) if labels else "restricted data"
    return (
        f"This question needs data you aren't cleared to see ({shown}). "
        f"Ask your administrator for access."
    )


def _label_from_synonyms(synonyms: Any) -> str:
    """First curated synonym, e.g. ["blood group, blood type"] -> "blood group"."""
    if isinstance(synonyms, str):
        synonyms = [synonyms]
    for entry in synonyms or []:
        # Stewards sometimes type several synonyms into one chip, comma-separated.
        first = str(entry).split(",")[0].strip()
        if first:
            return first
    return ""


async def restricted_column_labels(
    refs: list[str],
    governance: ColumnGovernance,
    *,
    datasource_id: str,
    schema_name: str,
    tenant_id: str,
    db: AsyncSession,
) -> list[str]:
    """
    Human labels for the restricted columns a query named, for the refusal
    message: the column's first curated synonym ("blood group"), else the
    column name itself. One indexed read. Never raises — on any failure the
    raw column names are used, because the refusal itself must still happen.

    `refs` are bare column names as find_restricted_columns returns them; the
    governance object says which tables they are restricted on, so a
    same-named public column elsewhere is not looked up.
    """
    wanted = {r.lower() for r in refs}
    pairs = sorted(
        (table, col) for table, cols in governance.restricted.items()
        for col in cols if col in wanted
    )
    labels: dict[str, str] = {}
    if pairs and db is not None:
        try:
            async with db.begin_nested():
                rows = (await db.execute(
                    text("""
                        SELECT lower(table_name) AS t, lower(column_name) AS c, synonyms
                        FROM column_annotations
                        WHERE datasource_id = :ds_id AND tenant_id = :tid
                          AND schema_name = :schema
                          AND lower(column_name) = ANY(:cols)
                    """),
                    {"ds_id": str(uuid.UUID(datasource_id)), "tid": tenant_id,
                     "schema": schema_name, "cols": sorted({c for _, c in pairs})},
                )).mappings().all()
            for row in rows:
                if (row["t"], row["c"]) in pairs and row["c"] not in labels:
                    label = _label_from_synonyms(row["synonyms"])
                    if label:
                        labels[row["c"]] = label
        except Exception:
            logger.warning("Could not read labels for restricted columns", exc_info=True)
    # One label per column, in the order the query named them; duplicates
    # (two columns sharing a synonym) collapse.
    out: list[str] = []
    for ref in refs:
        label = labels.get(ref.lower(), ref)
        if label not in out:
            out.append(label)
    return out


async def check_restricted_reference(
    sql: str,
    *,
    engine: str,
    datasource_id: str,
    schema_name: str,
    tenant_id: str,
    db: AsyncSession,
    clearance: Optional[Clearance],
) -> Optional[str]:
    """
    The deterministic restricted-column gate on generated or typed SQL.

    Returns the refusal message when `sql` names a restricted column the caller
    is not cleared for, else None. Terminal by design (2026-11-02 product
    decision): the caller stops the turn and shows the message; it never asks
    the model to regenerate around the column.

    SQL that cannot be parsed for this check is refused too (fails closed, see
    sql_validator.find_restricted_columns).
    """
    from app.modules.nl_query.sql_validator import find_restricted_columns

    governance = await load_governance(
        datasource_id=datasource_id, schema_name=schema_name,
        tenant_id=tenant_id, db=db, clearance=clearance,
    )
    if not governance.restricted:
        return None
    try:
        refs = find_restricted_columns(sql, governance.is_restricted_column, engine=engine)
    except ValueError:
        logger.warning("Could not parse SQL for the restricted-column check; refusing.")
        return (
            "The generated query could not be verified against this data "
            "source's column access rules and was not run. Please rephrase "
            "your question."
        )
    if not refs:
        return None
    logger.warning("Blocked restricted-column query: %s", refs)
    labels = await restricted_column_labels(
        refs, governance, datasource_id=datasource_id, schema_name=schema_name,
        tenant_id=tenant_id, db=db,
    )
    return restricted_refusal_message(labels)


async def load_governance(
    *,
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
    clearance:     Optional[Clearance] = None,
) -> ColumnGovernance:
    """
    Load the governed column sets for one schema, as seen by one caller.

    `clearance` defaults to none — the strictest reading — so any call site
    that forgets to pass it fails safe rather than silently ungoverned.

    Never raises: a failure here must not take down a query. It logs loudly
    and returns an EMPTY governance set — which is fail-OPEN, and that is a
    deliberate, uncomfortable trade worth naming. Failing closed would mean a
    transient metadata-DB blip blocks every query in the product; failing open
    means a blip briefly degrades masking. The tags live in the same database
    as everything else the request already needed, so a failure here almost
    certainly means the request was going to fail anyway.

    THERE WAS AN UNCONDITIONAL `return _EMPTY` HERE. It disabled layers 2 and 3
    outright — both consume the object this returns — while three commented-out
    clauses in context_builder disabled layer 1, so the product enforced
    nothing at all and said nothing about it. The cause was real (the bare-name
    over-matching described in the module docstring) but the remedy was not:
    the classification stayed visible in the UI, no test went red, and a
    Grafana panel went on reporting restricted-column counts.

    If enforcement has to be switched off again, set
    COLUMN_GOVERNANCE_ENABLED=false. It is greppable, it is visible in the
    environment, and it does not require a deploy to undo.
    """
    if not settings.column_governance_enabled:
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
                  -- Everything the four-tier policy can act on. `internal`
                  -- and `public` are deliberately absent: they carry no
                  -- behaviour, so loading them would only add rows to filter
                  -- out again in build_governance.
                  AND (pii_flag = true
                       OR sensitivity_tag IN (:restricted, :confidential))
            """),
            {
                "ds_id":        str(uuid.UUID(datasource_id)),
                "tid":          tenant_id,
                "schema":       schema_name,
                "restricted":   TIER_RESTRICTED,
                "confidential": TIER_CONFIDENTIAL,
            },
        )
    except Exception:
        logger.warning(
            "Could not load column governance for %s/%s — proceeding WITHOUT "
            "PII masking or restricted-column filtering for this request.",
            datasource_id, schema_name, exc_info=True,
        )
        return _EMPTY

    governance = build_governance(
        [dict(r) for r in result.mappings().all()], clearance,
    )
    if not governance.is_empty:
        logger.debug(
            "Governance for %s/%s: restricted on %d table(s), masked on %d.",
            datasource_id, schema_name,
            len(governance.restricted), len(governance.masked),
        )
    return governance


def mask_rows(
    columns:    list[str],
    rows:       list[list],
    governance: ColumnGovernance,
    *,
    column_sources: Optional[dict[str, set[str]]] = None,
    query_tables:   Optional[list[str]] = None,
    column_origins: Optional[dict[str, set[tuple[str, Optional[str]]]]] = None,
) -> tuple[list[list], list[str]]:
    """
    Redact values in any returned column that is governed.

    Returns (rows, masked_column_names). Rows are rebuilt rather than mutated
    in place so a caller holding the original list — a cache, a retry buffer —
    cannot be surprised by values changing underneath it.

    Applied at the executor boundary specifically so masked values flow into
    the narrative, the visualization payload and any PDF export for free,
    rather than each of those needing to remember to redact.

    THREE RUNGS, most precise first, because a result set gives you column
    NAMES and not the tables they came from:

      1. `column_sources[name]` — the exact binding, resolved from the query's
         AST by sql_validator.map_output_columns. This is the normal path, and
         the reason `SELECT name FROM country` no longer masks a country name
         just because `applicant.name` is tagged.
      2. `query_tables` — no binding, but we know which tables the statement
         reads. This is the `SELECT *` case: sqlglot cannot expand a star
         without the real schema, so scope the check to that query's tables.
      3. bare names across the whole schema — reached only when the SQL could
         not be parsed at all.

    Each rung down is more conservative, and the direction is deliberate: an
    over-masked cell costs one answer, a leaked value cannot be recalled.
    Blocking (layer 2) fails the opposite way and refuses instead of guessing.
    """
    if governance.is_empty or not columns or not rows:
        return rows, []

    def _governed(name: str) -> bool:
        # ORIGIN CHECK FIRST (2026-10-18). The rungs below match the OUTPUT
        # name, so a renamed value — `SELECT name AS x FROM applicant`, or a
        # column renamed inside a CTE and selected again outside it — escaped
        # masking (governance holds `name`, the result says `x`). The origins
        # (sql_validator.map_output_origins) name the SOURCE column. This only
        # originally only ADDED masking. Precise scope-aware origins are now
        # authoritative; unresolved origins retain the conservative fallback.
        key = (name or "").lower()
        if column_origins is not None and key in column_origins:
            # A resolved origin is authoritative, including a constant/count
            # with no value column. Unknown lineage carries ANY_COLUMN and
            # remains conservative; parse failures retain the fallback below.
            return any(governance.origin_should_mask(t, c) for t, c in column_origins[key])
        sources = (column_sources or {}).get((name or "").lower())
        if sources:
            return any(governance.should_mask(name, t) for t in sources)
        if query_tables:
            return any(governance.should_mask(name, t) for t in query_tables)
        return governance.should_mask(name, None)

    mask_idx = [i for i, name in enumerate(columns) if _governed(name)]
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
