"use client";

/**
 * component/insight/FeedbackReasonModal.tsx
 * ─────────────────────────────────────────
 * "Why wasn't this right?" — opened right after a thumbs-down on a query
 * result.
 *
 * WHY THIS EXISTS
 *   A bare thumbs-down says the answer was wrong but not which part, so the
 *   backend's known-mistakes context deliberately never shows such a turn to
 *   the SQL model. Every thumbs-down was therefore lost as a learning signal.
 *   This dialog collects the reason(s) and, optionally, the user's own words
 *   ("it should only count active staff"), stored on nl_query_history
 *   (migration 0030). Phase 1 only RECORDS them; nothing reaches a prompt.
 *
 * FLOW
 *   The thumbs-down itself is saved BEFORE this opens, so Close / Escape loses
 *   nothing — it only skips the optional detail. Submit re-sends the rating
 *   with the detail (the endpoint overwrites, so the two calls are idempotent).
 *   Submit needs at least one reason or a comment: an empty submit would just
 *   repeat the rating already saved.
 *
 * The reason codes mirror FEEDBACK_REASONS in api/app/db/models/nl_query.py
 * and the FeedbackReason Literal in api/app/modules/nl_query/schemas.py —
 * change all three together (an unknown code is refused with HTTP 422).
 */

import { useState } from "react";

import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
import Modal from "@/app/component/modal/Modal";

export type FeedbackReason =
  | "wrong_numbers"
  | "wrong_records"
  | "wrong_period"
  | "misunderstood"
  | "wrong_visual"
  | "error_or_slow"
  | "other";

/** Display order and wording. Worded for data answers, not generic chat. */
export const FEEDBACK_REASON_OPTIONS: { code: FeedbackReason; label: string }[] = [
  { code: "wrong_numbers", label: "Wrong numbers" },
  { code: "wrong_records", label: "Included records it shouldn't / missed some" },
  { code: "wrong_period",  label: "Wrong time period" },
  { code: "misunderstood", label: "Misunderstood my question" },
  { code: "wrong_visual",  label: "Wrong chart or layout" },
  { code: "error_or_slow", label: "Error or too slow" },
  { code: "other",         label: "Other" },
];

/** Same ceiling the API enforces (FeedbackRequest.comment max_length). */
export const FEEDBACK_COMMENT_MAX = 1000;

export interface FeedbackDetail {
  reasons: FeedbackReason[];
  comment: string | null;
}

export default function FeedbackReasonModal({
  question,
  onSubmit,
  onClose,
}: {
  /** The question that produced the rated answer — shown for context. */
  question?: string;
  /** Rejects on failure; the dialog then stays open so nothing typed is lost. */
  onSubmit: (detail: FeedbackDetail) => Promise<void>;
  onClose: () => void;
}) {
  const [reasons, setReasons] = useState<FeedbackReason[]>([]);
  const [comment, setComment] = useState("");
  const [saving, setSaving] = useState(false);

  const trimmed = comment.trim();
  const canSubmit = (reasons.length > 0 || trimmed.length > 0) && !saving;

  // Multi-select: a click toggles one reason, keeping the display order.
  const toggle = (code: FeedbackReason) =>
    setReasons((prev) =>
      prev.includes(code)
        ? prev.filter((c) => c !== code)
        : FEEDBACK_REASON_OPTIONS.map((o) => o.code).filter(
            (c) => c === code || prev.includes(c),
          ),
    );

  const submit = async () => {
    if (!canSubmit) return;
    setSaving(true);
    try {
      await onSubmit({ reasons, comment: trimmed || null });
      onClose();
    } catch {
      // The page-level handler already showed an error toast; keep the
      // dialog (and what the user typed) so they can try again.
      setSaving(false);
    }
  };

  return (
    <Modal
      title="Why wasn't this right?"
      icon="alert"
      subtitle="Your rating is saved. Telling us why helps us find and fix the mistake."
      size="md"
      busy={saving}
      // Ask before discarding only when there is something to lose.
      dirty={reasons.length > 0 || trimmed.length > 0}
      onClose={onClose}
      footer={
        <>
          <span className="foot-note">You can select more than one</span>
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={saving}>
            Skip
          </button>
          <button type="button" className="btn btn-primary" onClick={submit} disabled={!canSubmit}>
            {saving ? <Spinner size={14} /> : <Icon name="check" size={14} />}
            {saving ? "Sending…" : "Submit feedback"}
          </button>
        </>
      }
    >
      <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
        {question && (
          <div className="field-hint">
            Question: <span style={{ color: "var(--text-muted)" }}>{question}</span>
          </div>
        )}

        <div
          role="group"
          aria-label="Reasons"
          style={{ display: "flex", flexWrap: "wrap", gap: 8 }}
        >
          {FEEDBACK_REASON_OPTIONS.map((o) => {
            const on = reasons.includes(o.code);
            return (
              <button
                key={o.code}
                type="button"
                className={`chip-option${on ? " on" : ""}`}
                // Larger than the default suggestion chip: these are the
                // dialog's main control, not an inline hint.
                style={{ fontSize: 12.5, padding: "6px 12px" }}
                aria-pressed={on}
                onClick={() => toggle(o.code)}
                disabled={saving}
              >
                {o.label}
              </button>
            );
          })}
        </div>

        <div className="field">
          <div className="field-row">
            <label htmlFor="feedback-comment">What should the answer have been? (optional)</label>
            <span className={`field-count${comment.length > FEEDBACK_COMMENT_MAX * 0.9 ? " near" : ""}`}>
              {comment.length}/{FEEDBACK_COMMENT_MAX}
            </span>
          </div>
          <textarea
            id="feedback-comment"
            className="input"
            rows={3}
            maxLength={FEEDBACK_COMMENT_MAX}
            placeholder="e.g. It should only count active employees in the PMO division."
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            disabled={saving}
          />
          <span className="field-hint">
            Be specific about what was wrong. Please don&apos;t include passwords or other
            personal details.
          </span>
        </div>
      </div>
    </Modal>
  );
}
