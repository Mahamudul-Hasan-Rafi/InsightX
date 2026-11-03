/**
 * Thumbs-down review queue — mirrors api/app/modules/feedback_review/schemas.py.
 *
 * A user's thumbs-down (with optional reasons and comment) waits here until a
 * curator decides what it teaches the system. Nothing a user writes reaches
 * the SQL model directly; only the curator's resolution does.
 */

import type { FeedbackReason } from "@/app/component/insight/FeedbackReasonModal";

/** How a thumbs-down was resolved. Mirrors FEEDBACK_REVIEW_STATUSES in
 *  api/app/db/models/nl_query.py (tests/test_feedback_review.py checks it). */
export type FeedbackReviewAction = "known_mistake" | "query_rule" | "dismissed";

export type FeedbackReviewFilter = "pending" | "reviewed" | "all";

export interface FeedbackReviewRefs {
  known_mistake_id?: string;
  example_id?: string;
  query_rule_id?: string;
}

export interface FeedbackReviewItem {
  query_id: string;
  created_at: string | null;
  user_id: string | null;
  question: string;
  /** Executed SQL, else the generated SQL. */
  sql: string | null;
  row_count: number | null;
  error_message: string | null;
  reasons: FeedbackReason[];
  comment: string | null;
  feedback_at: string | null;
  /** null = still pending. */
  review_status: FeedbackReviewAction | null;
  reviewed_by: string | null;
  reviewed_at: string | null;
  review_note: string | null;
  review_refs: FeedbackReviewRefs | null;
}

export interface FeedbackReviewList {
  items: FeedbackReviewItem[];
  pending_count: number;
  /** Whether reviewed known mistakes / corrected examples currently reach SQL prompts
   *  (backend REVIEWED_FEEDBACK_IN_PROMPTS_ENABLED). */
  in_prompts: boolean;
}

export interface ResolveFeedbackPayload {
  action: FeedbackReviewAction;
  diagnostic?: string | null;
  corrected_sql?: string | null;
  query_rule_id?: string | null;
  note?: string | null;
  /** Keep values the server flagged as specific to this one question. */
  allow_specific_values?: boolean;
}
