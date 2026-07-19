/**
 * lib/types/interface/features/insight.interface.ts
 *
 * M4 — Create Insight / US 111863 + US 111864.
 * Mirrors api/app/modules/insights/schemas.py field-for-field.
 */
import type { Visualization } from "./visualization.interface";

/** Point-in-time snapshot captured when an insight is saved. */
export interface ResultSnapshot {
  columns: string[];
  rows: unknown[][];
  row_count: number;
  visualization: Visualization | null;
  /** True if `rows` was capped at save/re-run time (see MAX_SNAPSHOT_ROWS on the backend). */
  snapshot_truncated?: boolean;
}

export interface InsightCreatePayload {
  title: string;
  nl_query: string;
  sql: string;
  datasource_id: string;
  schema_name: string | null;
  chart_type: string;
  result_schema: ResultSnapshot;
  source_conversation_id?: string | null;
  source_message_id?: string | null;
}

export interface InsightSummary {
  id: string;
  title: string;
  chart_type: string;
  datasource_id: string;
  datasource_name: string | null;
  created_at: string;
}

export interface InsightListResult {
  items: InsightSummary[];
  total: number;
  limit: number;
  offset: number;
}

export interface InsightDetail {
  id: string;
  tenant_id: string;
  user_id: string;
  title: string;
  nl_query: string;
  sql: string;
  datasource_id: string;
  datasource_name: string | null;
  schema_name: string | null;
  chart_type: string;
  result_schema: ResultSnapshot;
  created_at: string;
  updated_at: string;
}

export interface InsightRerunResult {
  id: string;
  result_schema: ResultSnapshot;
  exec_ms: number;
}
