// web/lib/types/interface/features/chat.interface.ts
//
// PURPOSE:
//   Shared TypeScript types for the chat/conversation domain.
//   Mirrors api/app/modules/chat/schemas.py (REST CRUD) plus the Socket.IO
//   event payload shapes emitted by api/app/modules/chat/socket_handlers.py
//   (sourced from api/app/modules/chat/service.py's run_message_pipeline()).

import type { Visualization } from './visualization.interface';

// ---------------------------------------------------------------------------
// REST — conversation CRUD
// ---------------------------------------------------------------------------

export interface CreateConversationPayload {
  datasource_id: string;
  schema_name: string;
}

export interface ConversationSummary {
  id: string;
  datasource_id: string;
  schema_name: string;
  title: string;
  created_at: string;
  updated_at: string;
}

/** Body for PATCH /chat/conversations/{id} — rename only. */
export interface ConversationRenamePayload {
  title: string;
}

/**
 * How the backend interpreted a turn's request — mirrors
 * api/app/modules/nl_query/intent/interpretation.py::request_interpretation().
 * Sent live as the `interpretation` socket event and persisted on the
 * assistant row (chat_messages.interpretation, alembic 0029).
 */
export interface RequestInterpretation {
  question: string;
  /** The standalone question SQL generation actually answered. */
  effective_question: string;
  /** True when effective_question differs from what the user typed. */
  rewritten: boolean;
  relation: string;
  /** A follow-up rewrite replaced conversation history for this turn. */
  followup_resolved: boolean;
  /** A "new topic" turn whose wording read as a refinement was rechecked against history. */
  refinement_reviewed: boolean;
  route: string;
}

export interface ChatMessageRecord {
  id: string;
  role: "user" | "assistant";
  content: string;
  intent?: string | null;
  /** Assistant rows of SQL turns only; null for older rows and non-SQL turns. */
  interpretation?: RequestInterpretation | null;
  sql?: string | null;
  columns?: string[] | null;
  rows?: unknown[][] | null;
  row_count?: number | null;
  exec_ms?: number | null;
  tables_used?: string[] | null;
  query_id?: string | null;
  error_message?: string | null;
  visualization?: Visualization | null;
  /** Structured answer of a `@schema-exploration` turn; null/absent for every other turn. */
  schema_exploration?: SchemaExplorationResponse | null;
  created_at: string;
}

export interface ConversationDetail extends ConversationSummary {
  messages: ChatMessageRecord[];
}

// ---------------------------------------------------------------------------
// Socket.IO — "send_message" event payload and the 8 progressive response events
// ---------------------------------------------------------------------------

export interface SendMessagePayload {
  conversation_id: string;
  question: string;
}

export interface StartEvent {
  message_id: string;
  question: string;
}

export interface IntentEvent {
  intent: string;
  reason: string;
}

/** `interpretation` socket event — emitted once the question resolver has decided. */
export type InterpretationEvent = RequestInterpretation;

export interface TablesEvent {
  tables: string[];
}

export interface SqlEvent {
  sql: string;
}

export interface ResultEvent {
  columns: string[];
  rows: unknown[][];
  row_count: number;
  exec_ms: number;
}

export interface NarrativeEvent {
  narrative: string;
}

export interface NarrativeChunkEvent {
  chunk: string;
}

/** The raw Visualization envelope (vizType/title/data) — no wrapper key. */
export type VisualizationEvent = Visualization;

export interface ChatErrorEvent {
  message: string;
}

export interface DoneEvent {
  message_id: string;
  query_id: string;
}

/** Emitted when the user stops an in-flight turn — see socket_handlers.py's cancel_message. */
export interface CancelledEvent {
  message_id: string;
  query_id: string;
}

/**
 * One PDF/Excel file produced by the report-export agent tool loop (see
 * api/app/modules/nl_query/agent/nodes/export_tool_node.py) — already
 * archived to the "Shared files" artifacts drawer by the time this event
 * fires. Same shape as ArtifactSummary, restricted to the two export types.
 */
export interface ExportedArtifact {
  id: string;
  artifact_type: "pdf_report" | "excel_export";
  title: string;
  filename: string;
  mime_type: string;
  size_bytes: number;
}

/** Emitted after "show X and generate a pdf/excel" (or a standalone export follow-up) finishes generating. */
export interface ExportReadyEvent {
  artifacts: ExportedArtifact[];
}

// ---------------------------------------------------------------------------
// @schema-exploration mode — mirrors
// api/app/modules/nl_query/schema_exploration/schemas.py::SchemaExplorationResponse.
// Every table, column and relationship here was validated against InsightX's
// own metadata within the caller's access scope; `is_pii` is the stored M2
// flag, never the model's opinion; `sample_values` is always [] today (no
// annotation stores sample values) and is kept for forward compatibility.
// ---------------------------------------------------------------------------

export type SchemaRelevance = "primary" | "supporting";
export type SchemaRelationshipType =
  | "one-to-many" | "many-to-one" | "one-to-one" | "many-to-many" | "unknown";
export type SchemaEdgeSource = "declared" | "inferred";
export type SchemaConfidence = "high" | "medium" | "low";

export interface SchemaColumn {
  column_name: string;
  data_type: string | null;
  is_primary_key: boolean;
  is_foreign_key: boolean;
  /** null = not recorded in the data dictionary. */
  nullable: boolean | null;
  description: string | null;
  is_pii: boolean;
  sensitivity_tag: string | null;
  sample_values: string[];
  why_relevant: string;
  // Curated structured metadata and the data-quality sentence, always from
  // the stored annotation. Optional: answers saved before these fields
  // existed do not carry them.
  synonyms?: string[];
  unit?: string | null;
  /** Set when the column is flagged masked_constant / stale / deprecated. */
  data_quality?: string | null;
}

export interface SchemaTable {
  table_name: string;
  schema_name: string | null;
  purpose: string;
  relevance: SchemaRelevance;
  columns: SchemaColumn[];
  pii_column_count: number;
  // Stored metadata — optional for the same reason as on SchemaColumn.
  synonyms?: string[];
  /** What one row is, e.g. "one row per employee per month". */
  grain?: string | null;
  /** A declared lookup table ("lookup table (code X -> label Y)") or the curated semantic role. */
  role?: string | null;
  data_quality?: string | null;
}

export interface SchemaRelationship {
  from_table: string;
  from_column: string;
  to_table: string;
  to_column: string;
  relationship_type: SchemaRelationshipType;
  source: SchemaEdgeSource;
  explanation: string;
}

export interface SchemaJoinPath {
  /** One short plain-language phrase: what data this join gives you. */
  description: string;
  path: string[];
  /**
   * Join condition of each hop, in path order ("ACCOUNTS.BR_CD = BRANCH.BR_CD").
   * Optional: answers saved before this field existed carry the conditions
   * inside `description` instead.
   */
  via?: string[];
  /**
   * Other relationships that also join a hop of this path, when a table pair
   * has several with different meanings. Optional: older answers lack it.
   */
  alternatives?: string[];
}

export interface SchemaExplorationResponse {
  mode: "schema_only";
  question: string;
  summary: string;
  tables: SchemaTable[];
  relationships: SchemaRelationship[];
  join_paths: SchemaJoinPath[];
  confidence: SchemaConfidence;
  caveats: string[];
  /** Set when the question also asked for data — explains why no rows were fetched. */
  live_data_note: string | null;
  /** Best accessible candidates when nothing matched confidently. */
  candidate_tables: string[];
  stats: Record<string, number>;
}

/** Emitted by a `@schema-exploration` turn before its `narrative` event. */
export type SchemaExplorationEvent = SchemaExplorationResponse;
