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
