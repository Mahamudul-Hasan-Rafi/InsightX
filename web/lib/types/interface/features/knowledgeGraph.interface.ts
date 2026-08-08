// web/lib/types/interface/features/knowledgeGraph.interface.ts
//
// Types mirroring api/app/modules/knowledge_graph/schemas.py. Keep in sync
// when the Pydantic models change.
//
// This is the OFFLINE schema-matching discovery pipeline — nothing here
// runs in the live SQL-generation hot path. Approved candidates land in
// `table_relationships` with discovery_method='value_overlap_verified'
// and are picked up by the existing NL-to-SQL context builder on its
// next index rebuild.

/** Request body for POST /api/v1/knowledge-graph/{ds_id}/discover. */
export interface DiscoveryPayload {
  schema_name: string;
}

/** Response body for POST /api/v1/knowledge-graph/{ds_id}/discover. */
export interface DiscoveryResult {
  datasource_id:    string;
  schema_name:      string;
  /** Column annotations turned into Neo4j Column nodes with embeddings. */
  columns_embedded: number;
  /** Semantic candidate edges created between columns (post-dedup). */
  candidates_found: number;
  /** Candidates whose values were actually queried against the live DB. */
  checked:          number;
  /** Candidates that passed the containment threshold and reached the review queue. */
  promoted:         number;
  /** Candidates that failed containment and were rejected before review. */
  rejected:         number;
  /** Verification errors (transient DB failures, permission issues, etc.). */
  errors:           number;
}

/**
 * One entry in the human review queue. Carries every piece of evidence
 * a reviewer needs to make a fast, informed decision without leaving
 * the page or re-investigating the schema themselves.
 */
export interface CandidateItem {
  /** Neo4j elementId of the SIMILAR_TO edge — opaque to the frontend, used to approve/reject. */
  candidate_id:     string;
  /** The higher-containment side (values are a subset of the referenced side). */
  from_table:       string;
  from_column:      string;
  /** The referenced side. */
  to_table:         string;
  to_column:        string;
  /** Human-written annotation for the from-column, null if never annotated. */
  from_annotation:  string | null;
  /** Human-written annotation for the to-column, null if never annotated. */
  to_annotation:    string | null;
  /** Cosine similarity between the two columns' annotation embeddings. 0-1. */
  similarity_score: number;
  /** Fraction of A's values that also appear in B. Point estimate (exact or sampled). 0-1. */
  containment_ab:   number;
  /** Fraction of B's values that also appear in A. Point estimate (exact or sampled). 0-1. */
  containment_ba:   number;
  /**
   * v2 sampling metadata — all nullable so a candidate written by v1
   * (before the cardinality-aware sampling upgrade) still deserializes.
   * A null is_exact_* is treated as `true` (backward-compat: pre-v2
   * edges were effectively exact because the sample was the full set
   * up to the old SAMPLE_SIZE ceiling).
   */
  /** One-sided 95% lower confidence bound on containment_ab. For exact measurements, equals containment_ab. */
  containment_ab_lower?: number | null;
  containment_ba_lower?: number | null;
  /** True = full population fetched (no uncertainty). False = random sample used. */
  is_exact_ab?: boolean | null;
  is_exact_ba?: boolean | null;
  /** True distinct-value count on the source side of each direction — used for tooltip context. */
  population_size_ab?: number | null;
  population_size_ba?: number | null;
}

export interface CandidateListResult {
  /** Only the requested page — see the `limit`/`offset` params on getKGCandidates. */
  items: CandidateItem[];
  /** Total candidates across ALL pages, not just `items.length`. Drives pagination math. */
  count: number;
}

export interface ReviewDecisionResult {
  candidate_id: string;
  decision:     "approved" | "rejected";
  detail:       string;
}

/** Response for GET /health — public, no auth. */
export interface KGHealthResult {
  neo4j_reachable: boolean;
}

// ---------------------------------------------------------------------------
// Full graph export + per-query traversed path — powers the "View knowledge
// graph" chat affordance. This is the LIVE Apache AGE join-path graph (see
// api/app/modules/nl_query/schema_graph.py), distinct from the offline
// Neo4j discovery pipeline everything above this line belongs to.
// ---------------------------------------------------------------------------

/** One FK edge, either resolved by AGE for a specific query (join_paths on
 *  a chat message / NLQueryHistory row) or a standing edge in the full
 *  graph export below. Same shape in both contexts. */
export interface JoinPathEdge {
  from_table: string;
  from_column: string;
  to_table: string;
  to_column: string;
  relationship_type: string; // "one-to-one" | "many-to-one" | "many-to-many"
}

/** Response for GET /api/v1/knowledge-graph/{ds_id}/graph — the entire
 *  current AGE graph, rendered as the backdrop a query's join_paths gets
 *  highlighted against. */
export interface FullGraphResult {
  datasource_id: string;
  nodes: string[];
  edges: JoinPathEdge[];
}
