"""
api/app/modules/knowledge_graph/schemas.py
─────────────────────────────────────────────
Pydantic models for the schema-matching discovery API.
"""

from typing import Optional
from pydantic import BaseModel, Field


class DiscoveryRequest(BaseModel):
    schema_name: str = Field(..., min_length=1)


class DiscoveryResponse(BaseModel):
    datasource_id:     str
    schema_name:       str
    columns_embedded:  int
    candidates_found:  int
    checked:           int
    promoted:          int
    rejected:          int
    errors:            int


class CandidateItem(BaseModel):
    """
    One row in the human review queue. Carries every piece of evidence a
    reviewer needs to make a fast, informed decision without re-investigating
    the schema themselves — the whole point of this pipeline over manual
    annotation from scratch.

    Naming convention on the containment fields:
      *_ab is the raw "A → B" direction of the stored row, where A is the
      lexicographically smaller (table, column) endpoint — the canonical
      storage order, NOT necessarily the "from" side. *_ba is the reverse.
      The UI labels these literally as "Contains A→B" / "Contains B→A" pills
      so a reviewer can inspect overlap in both directions without needing to
      know which side ended up as "from" (which is set by whichever direction
      had the higher point estimate — see containment_verifier).

    Sampling-related fields (v2):
      containment_*_lower is the ONE-SIDED 95% LOWER CONFIDENCE BOUND on
      the ratio — what actually gets compared against CONTAINMENT_THRESHOLD
      for the promotion decision. For low-cardinality columns (the common
      case: status / type / code columns), the exact set is fetched and
      lower == ratio exactly, so there's no daylight between the two.
      is_exact_* flags let the UI label a pill "100% (exact)" vs
      "~92% (≥88% at 95% conf.)" so a reviewer knows which measurements
      are direct vs. estimated. population_size_* is the source column's
      true distinct-value count, useful for tooltip context (e.g. "sampled
      2000 out of 47,392").
    """
    # kg_relationship_candidates.id, used to approve/reject. Opaque to the
    # client — it was a Neo4j elementId before the pipeline moved to Postgres
    # and is a UUID string now; the frontend has never parsed it either way.
    candidate_id:     str
    from_table:       str
    from_column:      str
    to_table:         str
    to_column:        str
    from_annotation:  Optional[str] = None
    to_annotation:    Optional[str] = None
    similarity_score: float
    containment_ab:   float
    containment_ba:   float
    # v2 sampling metadata. Optional because every one of these columns is
    # nullable — they are written only by containment verification. The
    # frontend treats a null is_exact as "exact" (lower == ratio), which is
    # also what kept pre-sampling-upgrade rows rendering correctly.
    containment_ab_lower: Optional[float] = None
    containment_ba_lower: Optional[float] = None
    is_exact_ab:          Optional[bool]  = None
    is_exact_ba:          Optional[bool]  = None
    population_size_ab:   Optional[int]   = None
    population_size_ba:   Optional[int]   = None


class CandidateListResponse(BaseModel):
    """`items` is only the requested page (see `limit`/`offset` on the GET
    endpoint); `count` is the TOTAL across every page, for pagination math."""
    items: list[CandidateItem]
    count: int


class ReviewDecisionResponse(BaseModel):
    candidate_id: str
    decision:     str   # "approved" | "rejected"
    detail:       str
