// web/lib/types/interface/features/chat.interface.ts
//
// PURPOSE:
//   Shared TypeScript types for the chat/conversation domain.
//   Mirrors api/app/modules/chat/schemas.py (REST CRUD) plus the Socket.IO
//   event payload shapes emitted by api/app/modules/chat/socket_handlers.py
//   (sourced from api/app/modules/chat/service.py's run_message_pipeline()).

import type { Visualization } from './visualization.interface';
import type { JoinPathEdge } from './knowledgeGraph.interface';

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

export interface ChatMessageRecord {
  id: string;
  role: "user" | "assistant";
  content: string;
  intent?: string | null;
  sql?: string | null;
  columns?: string[] | null;
  rows?: unknown[][] | null;
  row_count?: number | null;
  exec_ms?: number | null;
  tables_used?: string[] | null;
  // KG join path actually used for this turn's SQL -- see migration 019.
  // null for single-table queries, conversational turns, or pre-migration rows.
  join_paths?: JoinPathEdge[] | null;
  query_id?: string | null;
  error_message?: string | null;
  visualization?: Visualization | null;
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

export interface TablesEvent {
  tables: string[];
}

export interface SqlEvent {
  sql: string;
  join_paths: JoinPathEdge[];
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
