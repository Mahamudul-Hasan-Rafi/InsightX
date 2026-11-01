"""
schema_exploration/retrieval.py
────────────────────────────────
Hybrid, access-filtered retrieval of candidate tables for a schema question.

Six ranked channels, fused with the SQL pipeline's own Reciprocal Rank Fusion
(context_builder.rank_fusion — the same arithmetic and the same K), plus an
exact-name pin applied after fusion:

  table-level (m3_table_embeddings, the M3 index)
    document   cosine over the whole-table document vector
    heading    cosine over the title+description vector (migration 026)
    lexical    Postgres full-text over the document (OR-ed lexemes, _TSQUERY_OR)
  column-level — COLUMNS VOTE FOR THEIR PARENT TABLE
    column_vector   cosine over the M3 column identity index
                    (m3_column_embeddings — kept current by every index run,
                    and its cards carry the structured business description,
                    synonyms, role, unit and code domain). Falls back to the
                    Knowledge-Graph vectors (kg_column_embeddings) only when
                    the M3 column index is disabled or holds nothing usable
                    for this datasource, so the channel count — and therefore
                    each channel's RRF weight — never changes.
    column_lexical  identifier + annotation matching over column_annotations:
                    a question term inside the column name, its legacy
                    annotation, its structured business description, its
                    curated synonyms, its semantic role, unit or temporal
                    role, or an underscore-separated PART of the name that
                    prefixes the term — which is what finds BR_CD for
                    "branch"; and, at a word start only, inside its extended
                    annotation or value semantics (code labels). Synonym hits
                    rank right after name hits.
    table_lexical   the same matching over table identity: the table name,
                    its curated synonyms and business domains, and (word-start
                    only) its description, business description, grain,
                    semantic role and extended annotation
  exact pin
    a table the question NAMES ("what does PYLEVAPR contain?") is placed first,
    in mention order, whatever the fusion said. Asking about a table by name
    and getting a different one back is the worst failure this mode can have.

Plural/singular: every lexical term also searches its singular form
("branches" -> BRANCH), and a term and its variant count as ONE hit, so a
plural question does not out-score a singular one for the same concept.

Embedding provenance: a question vector is only compared with vectors from
the SAME embedding model. When the caller supplies the fingerprint resolver
(the service does, for the real embedder), dense channels keep rows whose
stored `embed_model` matches — `NULL` (rows written before migration 027) is
kept on the table index, as the legacy SQL selector does, because excluding
it would empty the channel on every un-reindexed datasource.

Session safety: channels run ONE AT A TIME, each inside its own SAVEPOINT. A
channel that fails (a missing table on a database stamped from another
branch, a dimension mismatch, a missing GIN index) rolls back only its
savepoint and contributes nothing; without the savepoint PostgreSQL would
abort the whole transaction and every later catalog query of the turn would
fail. (They were once launched with asyncio.gather on one session; the
asyncpg adapter serialises statements on a connection anyway, so that bought
no parallelism and made savepoints impossible.)

Why not only vectors: a question such as "where is branch information stored"
has to find BR_CD, BRN_CODE and BRANCH_MASTER alike, and no embedding of an
abbreviation reliably lands next to the word it abbreviates. The lexical
channels are what make abbreviated schemas searchable; the vector channels
and curated synonyms are what make business vocabulary searchable.

ACCESS IS APPLIED INSIDE EVERY QUERY (UPPER(table_name) = ANY(:allowed_upper)
plus the restricted-column predicate on column rows), so each channel's top_k
is filled with rows the caller may see. Filtering AFTER retrieval would let a
user with a narrow grant retrieve k inaccessible rows and end up with none.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterable, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.llm_factory import get_embeddings
from app.modules.nl_query.context_builder import _TSQUERY_AND, _TSQUERY_OR, rank_fusion
from app.modules.nl_query.schema_exploration.access import AccessScope
from app.modules.nl_query.schema_exploration.config import SchemaExplorationConfig

logger = logging.getLogger(__name__)

# Words that say nothing about WHICH table — the vocabulary of asking a schema
# question rather than of the schema. Removed from the lexical channels so
# "where is branch information stored" searches for BRANCH, not for STORED.
_STOPWORDS = frozenset("""
    the a an and or of in on for to with by at from into about as is are was were be been
    being this that these those which what where when how who whom whose why does do did
    have has had having can could should would will shall may might must
    table tables column columns field fields schema data information info record records
    stored store stores storing hold holds holding contain contains containing kept keep
    find show list give tell describe explain relate related relation relationship relationships
    relates connect connected connection link linked links join joins joined between
    all any some each every there their them they its it me my our we you your
    please need want know like also just only other more most
""".split())

_TERM_RE = re.compile(r"[A-Za-z][A-Za-z0-9]{2,}")
# Physical identifiers as a developer types them (PYLEVAPR, ACCT_NO, "Branch").
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$#]*")
_MAX_TERMS = 12
# How many matched columns to remember per table for the context builder.
_MAX_HITS_PER_TABLE = 8


def singular(word: str) -> str:
    """
    A conservative English singular for an UPPERCASE term — only the regular
    plural endings, and never for short words or -SS/-US/-IS endings (STATUS,
    CLASS, ANALYSIS stay as they are). A wrong stem costs at most one noisier
    lexical match; a missing one is exactly the plural question that found
    nothing.
    """
    w = word.upper()
    if len(w) <= 4 or w.endswith(("SS", "US", "IS")):
        return w
    if w.endswith("IES"):
        return w[:-3] + "Y"
    if w.endswith(("SSES", "XES", "CHES", "SHES", "ZES")):
        return w[:-2]
    if w.endswith("S"):
        return w[:-1]
    return w


def extract_terms(question: str) -> list[str]:
    """
    Uppercased search terms from the question: alphanumeric words of 3+
    characters minus the stopwords, deduplicated, in order of appearance.
    Alphanumeric only, so a term can never carry a LIKE wildcard, a regex
    metacharacter or a quote.
    """
    out: list[str] = []
    for word in _TERM_RE.findall(question or ""):
        w = word.upper()
        if word.lower() in _STOPWORDS or w in out:
            continue
        out.append(w)
        if len(out) >= _MAX_TERMS:
            break
    return out


def term_variants(terms: Iterable[str]) -> tuple[list[str], list[str]]:
    """
    Parallel (term, root) arrays for the lexical SQL: every term plus its
    singular, both carrying the singular as their root. The SQL counts
    DISTINCT roots, so "BRANCHES" and "BRANCH" are one hit, not two.
    """
    pairs: dict[str, str] = {}
    for t in terms:
        root = singular(t)
        pairs.setdefault(t, root)
        pairs.setdefault(root, root)
    return list(pairs.keys()), list(pairs.values())


def exact_table_mentions(question: str, known_tables: Iterable[str]) -> list[str]:
    """
    Tables the question names outright, in mention order, in stored casing.

    A token matches a table when it equals the table name case-insensitively,
    or when their singulars agree ("customers" -> CUSTOMER, "account" ->
    ACCOUNTS). Stopwords and tokens under three characters never match, so
    "data" or "id" cannot pin a table that happens to be called that.
    `known_tables` is already restricted to the caller's grants, so a pin can
    never name a table the caller may not see.
    """
    by_key: dict[str, str] = {}
    for t in known_tables:
        if t:
            by_key.setdefault(t.upper(), t)
            by_key.setdefault(singular(t), t)
    out: list[str] = []
    for token in _IDENT_RE.findall(question or ""):
        if len(token) < 3 or token.lower() in _STOPWORDS:
            continue
        hit = by_key.get(token.upper()) or by_key.get(singular(token))
        if hit and hit not in out:
            out.append(hit)
    return out


@dataclass
class RetrievalResult:
    # Fused ranking of table names, in the casing the metadata stores.
    # Exact mentions (see `exact_tables`) come first.
    tables: list[str]
    # UPPER table name -> matched column names (from the column channels).
    column_hits: dict[str, list[str]] = field(default_factory=dict)
    # Per-channel row counts, for logging and tests.
    channel_sizes: dict[str, int] = field(default_factory=dict)
    embedding_ok: bool = True
    terms: list[str] = field(default_factory=list)
    # Tables the question named outright (stored casing), pinned first.
    exact_tables: list[str] = field(default_factory=list)
    # Channels that failed, as "name:ErrorClass" — diagnostic only.
    degraded: list[str] = field(default_factory=list)
    # The embedding fingerprint the dense channels were filtered by, if known.
    embed_model: Optional[str] = None


EmbeddingsFactory = Callable[..., Awaitable[Any]]
FingerprintFn = Callable[..., Awaitable[str]]


async def retrieve(
    question: str,
    *,
    datasource_id: str,
    schema_name: str,
    tenant_id: str,
    scope: AccessScope,
    cfg: SchemaExplorationConfig,
    db: AsyncSession,
    embeddings_factory: EmbeddingsFactory = get_embeddings,
    embed_fingerprint_fn: Optional[FingerprintFn] = None,
    known_tables: Iterable[str] = (),
    context_question: Optional[str] = None,
) -> RetrievalResult:
    """
    Run every channel and fuse. Never raises for a channel failure.

    `context_question` — the earlier question of a follow-up turn ("and how
    does it link to payroll?"). It is searched TOGETHER with the current one
    so a pronoun's referent is retrieved, the same idea as the SQL pipeline's
    topic-aware retrieval; exact pins come from the current question only.
    """
    search_text = f"{context_question}\n{question}" if context_question else question
    terms = extract_terms(question)
    for t in extract_terms(context_question or ""):
        if t not in terms and len(terms) < _MAX_TERMS:
            terms.append(t)
    like_terms, like_roots = term_variants(terms)

    base: dict[str, Any] = {
        "ds_id": datasource_id, "tid": tenant_id, "schema": schema_name,
        "k": cfg.channel_depth, "col_k": cfg.column_top_k,
        **scope.sql_params(),
    }
    table_pred = scope.table_predicate("table_name")
    degraded: list[str] = []

    async def channel(name: str, sql: str, params: dict[str, Any]) -> list[Any]:
        """One ranked list inside its own savepoint; a failing channel contributes nothing."""
        try:
            async with db.begin_nested():
                return list((await db.execute(text(sql), params)).mappings().all())
        except Exception as exc:
            degraded.append(f"{name}:{type(exc).__name__}")
            logger.warning("Schema exploration retrieval channel %s unavailable (%s).", name, type(exc).__name__)
            return []

    # ── Question embedding (shared by the three vector channels) ───────────
    q_vec: Optional[str] = None
    embedding_ok = True
    try:
        embedder = await embeddings_factory(tenant_id=tenant_id, db=db)
        vector = await embedder.aembed_query(search_text)
        q_vec = "[" + ",".join(str(v) for v in vector) + "]"
    except Exception as exc:
        # Lexical channels still run — an unreachable embedding host degrades
        # the ranking, it does not fail the turn.
        embedding_ok = False
        degraded.append(f"embedding:{type(exc).__name__}")
        logger.warning("Schema exploration: question embedding failed (%s) — lexical channels only.",
                       type(exc).__name__)

    # Which model produced the question vector — so it is compared only with
    # vectors of the same model. Unknown -> no provenance filter (the legacy
    # behaviour), never a failed turn.
    embed_model: Optional[str] = None
    if q_vec is not None and embed_fingerprint_fn is not None:
        try:
            async with db.begin_nested():
                embed_model = await embed_fingerprint_fn(tenant_id=tenant_id, db=db)
        except Exception as exc:
            degraded.append(f"embed_fingerprint:{type(exc).__name__}")

    # Live-metadata guard for the table index: an index row can outlive the
    # reconcile that marked its table stale until the next index run.
    not_stale = """
          AND NOT EXISTS (SELECT 1 FROM table_annotations s
              WHERE s.datasource_id = m3_table_embeddings.datasource_id
                AND s.tenant_id = m3_table_embeddings.tenant_id
                AND s.schema_name = m3_table_embeddings.schema_name
                AND s.table_name = m3_table_embeddings.table_name AND s.is_stale)"""

    rows_by_channel: dict[str, list[Any]] = {}

    if q_vec is not None:
        vec = {**base, "q_vec": q_vec}
        table_model = ""
        if embed_model:
            vec["embed_model"] = embed_model
            table_model = " AND (embed_model IS NULL OR embed_model = :embed_model)"
        rows_by_channel["document"] = await channel("document", f"""
            SELECT table_name
            FROM m3_table_embeddings
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema{table_pred}{table_model}{not_stale}
            ORDER BY embedding <=> CAST(:q_vec AS vector)
            LIMIT :k
        """, vec)
        rows_by_channel["heading"] = await channel("heading", f"""
            SELECT table_name
            FROM m3_table_embeddings
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema{table_pred}{table_model}{not_stale}
              AND heading_embedding IS NOT NULL
            ORDER BY heading_embedding <=> CAST(:q_vec AS vector)
            LIMIT :k
        """, vec)

        # Column vectors. Both sources are joined to column_annotations so the
        # stale and restricted predicates the catalog applies are applied HERE
        # too — a restricted column must not even cast a vote. (The M3 index
        # never holds restricted columns — it is built at the strictest
        # setting — but the join also catches a column restricted or marked
        # stale AFTER its last index run.)
        column_rows: list[Any] = []
        if settings.m3_column_index_enabled:
            m3_model = " AND e.embed_model = :embed_model" if embed_model else ""
            column_rows = await channel("column_vector", f"""
                SELECT e.table_name, e.column_name
                FROM m3_column_embeddings e
                JOIN column_annotations ca
                  ON ca.id = e.column_annotation_id
                 AND ca.datasource_id = e.datasource_id AND ca.tenant_id = e.tenant_id
                 AND ca.schema_name = e.schema_name
                 AND ca.table_name = e.table_name AND ca.column_name = e.column_name
                WHERE e.datasource_id = :ds_id AND e.tenant_id = :tid AND e.schema_name = :schema
                  AND (ca.is_stale = false OR ca.is_stale IS NULL)
                  {scope.restricted_predicate("ca.sensitivity_tag")}{scope.table_predicate("e.table_name")}{m3_model}
                ORDER BY e.embedding <=> CAST(:q_vec AS vector)
                LIMIT :col_k
            """, vec)
        if not column_rows:
            column_rows = await channel("column_vector_kg", f"""
                SELECT k.table_name, k.column_name
                FROM kg_column_embeddings k
                JOIN column_annotations ca
                  ON ca.datasource_id = k.datasource_id AND ca.schema_name = k.schema_name
                 AND ca.table_name = k.table_name AND ca.column_name = k.column_name
                WHERE k.datasource_id = :ds_id AND k.tenant_id = :tid AND k.schema_name = :schema
                  AND (ca.is_stale = false OR ca.is_stale IS NULL)
                  {scope.restricted_predicate("ca.sensitivity_tag")}{scope.table_predicate("k.table_name")}
                ORDER BY k.embedding <=> CAST(:q_vec AS vector)
                LIMIT :col_k
            """, vec)
        rows_by_channel["column_vector"] = column_rows

    # Lexical over the table document (the SQL pipeline's channel, same query form).
    lex_query = _TSQUERY_OR if settings.retrieval_lexical_or_enabled else _TSQUERY_AND
    rows_by_channel["lexical"] = await channel("lexical", f"""
        SELECT table_name
        FROM m3_table_embeddings
        WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema{table_pred}{not_stale}
          AND to_tsvector('english', coalesce(embedded_text, '')) @@ {lex_query}
        ORDER BY ts_rank_cd(to_tsvector('english', coalesce(embedded_text, '')), {lex_query}) DESC
        LIMIT :k
    """, {**base, "q_text": search_text})

    if like_terms:
        lex = {**base, "terms": like_terms, "roots": like_roots}
        # Identifier matching. The disjuncts, in order of precision: the term
        # inside the column name; inside its curated synonyms; inside its
        # legacy annotation or structured business description; inside its
        # semantic role / unit / temporal role; at a word start in its
        # extended annotation or value semantics; or an underscore-separated
        # part of the name that PREFIXES the term (BR -> BRANCH, CUST ->
        # CUSTOMER). name_hit sorts whole-term name matches first,
        # synonym_hit next; the annotation matches only add to `hits`.
        rows_by_channel["column_lexical"] = await channel("column_lexical", f"""
            WITH t AS (
                SELECT * FROM unnest(CAST(:terms AS text[]), CAST(:roots AS text[])) AS x(term, root)
            )
            SELECT ca.table_name, ca.column_name,
                   COUNT(DISTINCT t.root) AS hits,
                   BOOL_OR(UPPER(ca.column_name) LIKE '%' || t.term || '%') AS name_hit,
                   BOOL_OR(UPPER(COALESCE(CAST(ca.synonyms AS text), '')) LIKE '%' || t.term || '%') AS synonym_hit
            FROM column_annotations ca
            JOIN t ON (
                   UPPER(ca.column_name) LIKE '%' || t.term || '%'
                OR UPPER(COALESCE(CAST(ca.synonyms AS text), '')) LIKE '%' || t.term || '%'
                OR UPPER(COALESCE(ca.annotation, '')) LIKE '%' || t.term || '%'
                OR UPPER(COALESCE(ca.business_description, '')) LIKE '%' || t.term || '%'
                OR UPPER(COALESCE(ca.semantic_role, '') || ' ' || COALESCE(ca.unit, '') || ' '
                         || COALESCE(ca.temporal_role, '')) LIKE '%' || t.term || '%'
                -- Free prose (extended notes, code labels in value_semantics):
                -- word starts only, for the reason the table channel gives.
                OR UPPER(COALESCE(ca.extended_annotation, '') || ' '
                         || COALESCE(CAST(ca.value_semantics AS text), '')) ~ ('\\m' || t.term)
                OR EXISTS (
                     SELECT 1 FROM unnest(string_to_array(UPPER(ca.column_name), '_')) AS part
                     WHERE length(part) BETWEEN 2 AND length(t.term) - 1
                       AND t.term LIKE part || '%'
                   )
            )
            WHERE ca.datasource_id = :ds_id AND ca.tenant_id = :tid AND ca.schema_name = :schema
              AND (ca.is_stale = false OR ca.is_stale IS NULL)
              {scope.restricted_predicate("ca.sensitivity_tag")}{scope.table_predicate("ca.table_name")}
            GROUP BY ca.table_name, ca.column_name
            ORDER BY name_hit DESC, synonym_hit DESC, hits DESC, length(ca.column_name) ASC,
                     ca.table_name, ca.column_name
            LIMIT :col_k
        """, lex)
        # Table identity matching. Name and curated identity (synonyms,
        # business domains) match as substrings like the column channel; the
        # prose (description, business description) only at a WORD START
        # (PostgreSQL `\m`), because a substring over free text would put
        # every table mentioning "code" or "date" into the channel — and by
        # RRF arithmetic mere presence in a channel is a large boost.
        # Column-only tables (no table_annotations row) match by name.
        rows_by_channel["table_lexical"] = await channel("table_lexical", f"""
            WITH t AS (
                SELECT * FROM unnest(CAST(:terms AS text[]), CAST(:roots AS text[])) AS x(term, root)
            ),
            u AS (
                SELECT ta.table_name,
                       UPPER(COALESCE(ta.description, '') || ' ' || COALESCE(ta.business_description, '')
                             || ' ' || COALESCE(ta.grain, '') || ' ' || COALESCE(ta.semantic_role, '')
                             || ' ' || COALESCE(ta.extended_annotation, '')) AS prose,
                       UPPER(COALESCE(CAST(ta.synonyms AS text), '') || ' '
                             || COALESCE(CAST(ta.business_domains AS text), '')) AS identity
                FROM table_annotations ta
                WHERE ta.datasource_id = :ds_id AND ta.tenant_id = :tid AND ta.schema_name = :schema
                  AND (ta.is_stale = false OR ta.is_stale IS NULL){scope.table_predicate("ta.table_name")}
                UNION ALL
                SELECT DISTINCT ca.table_name, '' AS prose, '' AS identity
                FROM column_annotations ca
                WHERE ca.datasource_id = :ds_id AND ca.tenant_id = :tid AND ca.schema_name = :schema
                  AND (ca.is_stale = false OR ca.is_stale IS NULL){scope.table_predicate("ca.table_name")}
                  AND NOT EXISTS (SELECT 1 FROM table_annotations ta2
                      WHERE ta2.datasource_id = ca.datasource_id AND ta2.tenant_id = ca.tenant_id
                        AND ta2.schema_name = ca.schema_name AND ta2.table_name = ca.table_name)
            )
            SELECT u.table_name,
                   COUNT(DISTINCT t.root) AS hits,
                   BOOL_OR(UPPER(u.table_name) LIKE '%' || t.term || '%') AS name_hit,
                   BOOL_OR(u.identity LIKE '%' || t.term || '%') AS synonym_hit
            FROM u
            JOIN t ON (
                   UPPER(u.table_name) LIKE '%' || t.term || '%'
                OR u.identity LIKE '%' || t.term || '%'
                OR u.prose ~ ('\\m' || t.term)
            )
            GROUP BY u.table_name
            ORDER BY name_hit DESC, synonym_hit DESC, hits DESC, length(u.table_name) ASC, u.table_name
            LIMIT :k
        """, lex)

    # ── Fold column hits into per-table votes + remember matched columns ────
    canonical: dict[str, str] = {}     # UPPER -> stored casing (first seen)
    column_hits: dict[str, list[str]] = {}
    channels: dict[str, list[str]] = {}

    def remember(name: str) -> str:
        key = (name or "").upper()
        canonical.setdefault(key, name)
        return key

    for ch, rows in rows_by_channel.items():
        ranked: list[str] = []
        for r in rows:
            key = remember(r["table_name"])
            if "column_name" in r:
                hits = column_hits.setdefault(key, [])
                if r["column_name"] not in hits and len(hits) < _MAX_HITS_PER_TABLE:
                    hits.append(r["column_name"])
            if key not in ranked:
                ranked.append(key)
        channels[ch] = ranked

    fused = rank_fusion(channels, top_k=cfg.table_top_k)

    # ── Exact pin: named tables first, in mention order ─────────────────────
    exact = exact_table_mentions(question, known_tables)
    for t in exact:
        remember(t)
    exact_keys = [t.upper() for t in exact]
    ordered_keys = list(dict.fromkeys([*exact_keys, *fused]))[: max(cfg.table_top_k, len(exact_keys))]

    sizes = {ch: len(rows) for ch, rows in rows_by_channel.items()}
    logger.info(
        "Schema exploration retrieval: %d tables fused from %s (terms=%s, exact=%s%s) for: %.80s",
        len(ordered_keys), sizes, terms, exact, f", degraded={degraded}" if degraded else "", question,
    )
    return RetrievalResult(
        tables=[canonical[k] for k in ordered_keys],
        column_hits=column_hits,
        channel_sizes=sizes,
        embedding_ok=embedding_ok,
        terms=terms,
        exact_tables=exact,
        degraded=degraded,
        embed_model=embed_model,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Follow-up turns
# ─────────────────────────────────────────────────────────────────────────────

# Words that only make sense by pointing back at the previous answer. "this"
# and "that" are deliberately absent: "where is this stored?" is usually a
# standalone question with a demonstrative, not a reference.
_REFERENCE_RE = re.compile(
    r"\b(it|its|they|them|their|theirs|these|those|same|above|previous|earlier|former|latter)\b"
    r"|^\s*(and|also|what about|how about|then)\b",
    re.IGNORECASE,
)


def followup_context(question: str, previous_question: Optional[str]) -> Optional[str]:
    """
    The earlier question to search WITH this one, or None.

    Only when there IS an earlier exploration question and the current one
    reads as dependent on it: a back-reference ("how does it relate to
    payroll?", "and the leave tables?") or no search term of its own. A
    standalone question is never mixed with the previous topic.
    """
    prev = (previous_question or "").strip()
    if not prev or not (question or "").strip():
        return None
    if _REFERENCE_RE.search(question) or not extract_terms(question):
        return prev
    return None
