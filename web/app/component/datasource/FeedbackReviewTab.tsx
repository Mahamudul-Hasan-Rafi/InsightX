"use client";

/*
 * Feedback — the thumbs-down review queue. Peer tab of Tables / Query Rules /
 * Code Annotations inside TableBrowserView. Backend:
 * api/app/modules/feedback_review/.
 *
 * WHY THIS EXISTS
 *   Users explain a thumbs-down (reasons + an optional comment), but nothing
 *   a user writes goes to the SQL model directly: a comment is unverified,
 *   once in a prompt it applies to every user of the datasource, and it is a
 *   prompt-injection surface. A curator decides here what each one teaches:
 *     * Known mistake — write WHAT was wrong (and optionally the corrected
 *       SQL). Future prompts about the same topic and tables see it.
 *     * Rule — the comment states a standing convention ("employee profiles
 *       include the decoded status"): opens the ordinary Query Rule editor,
 *       pre-filled, then links the saved rule.
 *     * Dismiss — not an SQL problem, or the feedback was wrong.
 *   Reopen undoes a decision (removes the known mistake / example it created;
 *   a linked rule stays — edit it on the Query Rules tab).
 *
 * Write controls need feat:annotation:edit, like the Query Rules tab.
 */

import { useState } from "react";
import useSWR, { useSWRConfig } from "swr";

import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
import QueryRuleModal from "@/app/component/datasource/QueryRuleModal";
import { FEEDBACK_REASON_OPTIONS } from "@/app/component/insight/FeedbackReasonModal";
import ConfirmModal from "@/app/component/modal/ConfirmModal";
import Modal from "@/app/component/modal/Modal";
import {
  getFeedbackReview,
  getQueryRules,
  matchesFeedbackReview,
  postReopenFeedback,
  postResolveFeedback,
} from "@/config/url.config";
import type { DatasourceRecord } from "@/lib/types/interface/features/datasource.interface";
import type {
  FeedbackReviewAction,
  FeedbackReviewFilter,
  FeedbackReviewItem,
  FeedbackReviewList,
  ResolveFeedbackPayload,
} from "@/lib/types/interface/features/feedbackReview.interface";
import type { QueryRuleListResult } from "@/lib/types/interface/features/queryRule.interface";
import { ApiError, get, post } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";

/** Same limits the API enforces (feedback_review/schemas.py). */
const MAX_DIAGNOSTIC = 2000;
const MAX_SQL = 8000;
const MAX_NOTE = 1000;

const REASON_LABEL = Object.fromEntries(FEEDBACK_REASON_OPTIONS.map((o) => [o.code, o.label]));

const DECISION: Record<FeedbackReviewAction, { label: string; pill: string }> = {
  known_mistake: { label: "Known mistake", pill: "pill-blue" },
  query_rule: { label: "Rule", pill: "pill-green" },
  dismissed: { label: "Dismissed", pill: "pill-slate" },
};

interface Props {
  source: DatasourceRecord;
  schema: string;
  /** feat:annotation:edit — without it every write control is disabled. */
  canEdit: boolean;
}

export default function FeedbackReviewTab({ source, schema, canEdit }: Props) {
  const [filter, setFilter] = useState<FeedbackReviewFilter>("pending");
  const listKey = getFeedbackReview(source.id, schema, filter);
  const { data, isLoading, error } = useSWR<FeedbackReviewList>(listKey, get, { keepPreviousData: true });
  // Trigger-table options for the rule editor — the SAME key and fetcher the
  // Query Rules tab uses, so the two never fight over one SWR entry.
  const { data: rules } = useSWR<QueryRuleListResult>(getQueryRules(source.id, schema), get);
  const { mutate } = useSWRConfig();

  // Which decision dialog is open, and for which item.
  const [mistakeFor, setMistakeFor] = useState<FeedbackReviewItem | null>(null);
  const [ruleFor, setRuleFor] = useState<FeedbackReviewItem | null>(null);
  const [dismissFor, setDismissFor] = useState<FeedbackReviewItem | null>(null);
  const [reopenFor, setReopenFor] = useState<FeedbackReviewItem | null>(null);

  /** Refresh every filter of the queue (an item moves between them). */
  const refresh = () => mutate(matchesFeedbackReview(source.id));

  async function resolve(item: FeedbackReviewItem, payload: ResolveFeedbackPayload) {
    await post<FeedbackReviewItem, ResolveFeedbackPayload>(
      postResolveFeedback(source.id, item.query_id, schema),
      payload,
    );
    await refresh();
  }

  async function confirmReopen() {
    const item = reopenFor;
    setReopenFor(null);
    if (!item) return;
    try {
      await post(postReopenFeedback(source.id, item.query_id, schema));
      toast.success("Decision undone — the feedback is pending again.");
      await refresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not reopen the feedback.");
    }
  }

  return (
    <div>
      <div className="card card-pad" style={{ marginBottom: 12 }}>
        <div className="row" style={{ alignItems: "center", gap: 10, flexWrap: "wrap" }}>
          <Icon name="message" size={16} style={{ color: "var(--text-faint)" }} />
          <h3 style={{ margin: 0, fontSize: 14, fontWeight: 600 }}>User feedback</h3>
          <span className="faint" style={{ fontSize: 12 }}>
            Answers users marked as wrong. Nothing here reaches the SQL model until you decide.
          </span>
          <div className="seg" role="radiogroup" aria-label="Show" style={{ marginLeft: "auto" }}>
            {(["pending", "reviewed", "all"] as FeedbackReviewFilter[]).map((f) => (
              <button
                key={f}
                type="button"
                role="radio"
                aria-checked={filter === f}
                className={filter === f ? "on" : ""}
                onClick={() => setFilter(f)}
              >
                {f === "pending" ? `Pending${data ? ` (${data.pending_count})` : ""}` : f === "reviewed" ? "Reviewed" : "All"}
              </button>
            ))}
          </div>
        </div>
      </div>

      {data && !data.in_prompts && (
        <div className="inline-banner" role="note" style={{ marginBottom: 12 }}>
          <Icon name="info" size={15} />
          <span>
            Reviewed known mistakes and corrected examples are saved but not yet used in prompts. An administrator
            turns them on (REVIEWED_FEEDBACK_IN_PROMPTS_ENABLED) after an evaluation. Rules created here apply at once.
          </span>
        </div>
      )}

      {isLoading && !data && (
        <div className="faint" style={{ fontSize: 13 }}>
          <Spinner size={12} /> Loading feedback…
        </div>
      )}
      {error && (
        <div style={{ color: "var(--danger)", fontSize: 13 }}>
          ⚠ Could not load feedback. {error instanceof Error ? error.message : ""}
        </div>
      )}
      {data && data.items.length === 0 && (
        <p className="muted" style={{ fontSize: 13 }}>
          {filter === "pending" ? "No feedback is waiting for review." : "Nothing to show."}
        </p>
      )}

      {data?.items.map((item) => (
        <FeedbackCard
          key={item.query_id}
          item={item}
          canEdit={canEdit}
          onKnownMistake={() => setMistakeFor(item)}
          onRule={() => setRuleFor(item)}
          onDismiss={() => setDismissFor(item)}
          onReopen={() => setReopenFor(item)}
        />
      ))}

      {mistakeFor && (
        <KnownMistakeModal
          item={mistakeFor}
          inPrompts={Boolean(data?.in_prompts)}
          onClose={() => setMistakeFor(null)}
          onSubmit={(diagnostic, correctedSql, allowSpecificValues) =>
            resolve(mistakeFor, {
              action: "known_mistake",
              diagnostic,
              corrected_sql: correctedSql,
              allow_specific_values: allowSpecificValues,
            })
          }
        />
      )}

      {ruleFor && (
        <QueryRuleModal
          key={`feedback-${ruleFor.query_id}`}
          datasourceId={source.id}
          schema={schema}
          listUrl={getQueryRules(source.id, schema)}
          rule={null}
          tableOptions={rules?.trigger_table_options ?? []}
          canEdit={canEdit}
          // The comment is the user's own words — a starting point the curator
          // edits into a convention, never stored as-is without review.
          seed={{ rule_text: ruleFor.comment ?? "" }}
          onClose={() => setRuleFor(null)}
          onSaved={() => void mutate(getQueryRules(source.id, schema))}
          onCreated={async (rule) => {
            const item = ruleFor;
            try {
              await resolve(item, { action: "query_rule", query_rule_id: rule.id });
            } catch (err) {
              toast.error(
                `The rule was created, but linking it to this feedback failed: ${
                  err instanceof Error ? err.message : "unknown error"
                }`,
              );
            }
          }}
        />
      )}

      {dismissFor && (
        <DismissModal
          item={dismissFor}
          onClose={() => setDismissFor(null)}
          onSubmit={(note) => resolve(dismissFor, { action: "dismissed", note })}
        />
      )}

      {reopenFor && (
        <ConfirmModal
          title="Reopen feedback"
          variant="primary"
          message={
            reopenFor.review_status === "query_rule" ? (
              <>The feedback becomes pending again. The rule it created stays — edit or delete it on the Query Rules tab.</>
            ) : reopenFor.review_status === "known_mistake" ? (
              <>The known mistake (and corrected example, if any) recorded from it is removed from future prompts.</>
            ) : (
              <>The feedback becomes pending again.</>
            )
          }
          confirmLabel="Reopen"
          onConfirm={confirmReopen}
          onCancel={() => setReopenFor(null)}
        />
      )}
    </div>
  );
}

/* ── One thumbs-down ────────────────────────────────────────────────────── */

function FeedbackCard({
  item,
  canEdit,
  onKnownMistake,
  onRule,
  onDismiss,
  onReopen,
}: {
  item: FeedbackReviewItem;
  canEdit: boolean;
  onKnownMistake: () => void;
  onRule: () => void;
  onDismiss: () => void;
  onReopen: () => void;
}) {
  const when = item.feedback_at ?? item.created_at;
  const decision = item.review_status ? DECISION[item.review_status] : null;
  const denied = canEdit ? undefined : "Requires annotation edit permission";
  return (
    <div className="card card-pad" style={{ marginBottom: 10 }}>
      <div className="row" style={{ alignItems: "flex-start", gap: 10 }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontWeight: 600, fontSize: 13.5 }}>{item.question}</div>
          <div className="faint" style={{ fontSize: 12, marginTop: 2 }}>
            {when ? new Date(when).toLocaleString() : "—"}
            {item.row_count != null && <> · {item.row_count.toLocaleString()} row(s)</>}
            {item.user_id && <> · by <span className="mono">{item.user_id.slice(0, 8)}</span></>}
          </div>
        </div>
        {decision && <span className={`pill ${decision.pill}`}>{decision.label}</span>}
      </div>

      {item.reasons.length > 0 && (
        <div className="row" style={{ gap: 6, flexWrap: "wrap", marginTop: 8 }}>
          {item.reasons.map((r) => (
            <span key={r} className="pill pill-amber">
              {REASON_LABEL[r] ?? r}
            </span>
          ))}
        </div>
      )}
      {item.comment && (
        <blockquote
          style={{ margin: "8px 0 0", padding: "6px 10px", borderLeft: "3px solid var(--border-strong)", fontSize: 13 }}
        >
          {item.comment}
        </blockquote>
      )}
      {!item.reasons.length && !item.comment && (
        <div className="faint" style={{ fontSize: 12, marginTop: 6 }}>No reason given — judge from the SQL.</div>
      )}

      {item.sql && (
        <details style={{ marginTop: 8 }}>
          <summary className="muted" style={{ fontSize: 12, cursor: "pointer" }}>SQL that produced the answer</summary>
          <SqlBlock sql={item.sql} />
        </details>
      )}

      {item.review_status ? (
        <div className="row" style={{ alignItems: "center", gap: 8, marginTop: 10, fontSize: 12 }}>
          <span className="muted">
            Reviewed {item.reviewed_at ? new Date(item.reviewed_at).toLocaleString() : ""}
            {item.review_note && <> — {item.review_note}</>}
          </span>
          <button className="btn btn-ghost btn-sm" style={{ marginLeft: "auto" }} onClick={onReopen}
                  disabled={!canEdit} title={denied ?? "Undo this decision"}>
            <Icon name="refresh" size={13} /> Reopen
          </button>
        </div>
      ) : (
        <div className="row" style={{ gap: 8, marginTop: 10, flexWrap: "wrap" }}>
          <button className="btn btn-primary btn-sm" onClick={onKnownMistake} disabled={!canEdit}
                  title={denied ?? "Record what was wrong; future prompts on this topic will see it"}>
            <Icon name="alert" size={13} /> Known mistake
          </button>
          <button className="btn btn-subtle btn-sm" onClick={onRule} disabled={!canEdit}
                  title={denied ?? "Turn a standing convention into a query rule"}>
            <Icon name="doc" size={13} /> Create rule
          </button>
          <button className="btn btn-ghost btn-sm" onClick={onDismiss} disabled={!canEdit}
                  title={denied ?? "Not an SQL problem, or the feedback was wrong"}>
            <Icon name="x" size={13} /> Dismiss
          </button>
        </div>
      )}
    </div>
  );
}

function SqlBlock({ sql }: { sql: string }) {
  return (
    <pre
      className="mono"
      style={{ whiteSpace: "pre-wrap", background: "var(--surface-2)", padding: 10, borderRadius: 6, marginTop: 6, fontSize: 12 }}
    >
      {sql}
    </pre>
  );
}

/* ── Known mistake dialog ───────────────────────────────────────────────── */

/** The 409 body the backend sends when the corrected SQL keeps question-specific values. */
interface SpecificValuesDetail {
  code: "specific_values";
  message: string;
  findings: string[];
}

function specificValuesOf(err: unknown): SpecificValuesDetail | null {
  if (!(err instanceof ApiError) || err.status !== 409) return null;
  const detail = (err.body as { detail?: unknown } | null)?.detail as Partial<SpecificValuesDetail> | undefined;
  return detail && detail.code === "specific_values" && Array.isArray(detail.findings)
    ? (detail as SpecificValuesDetail)
    : null;
}

function KnownMistakeModal({
  item,
  inPrompts,
  onClose,
  onSubmit,
}: {
  item: FeedbackReviewItem;
  /** Whether reviewed feedback currently reaches prompts — only changes the wording. */
  inPrompts: boolean;
  onClose: () => void;
  onSubmit: (diagnostic: string, correctedSql: string | null, allowSpecificValues: boolean) => Promise<void>;
}) {
  const [diagnostic, setDiagnostic] = useState("");
  const [correctedSql, setCorrectedSql] = useState("");
  const [saving, setSaving] = useState(false);
  // A 422 (unparseable SQL, unknown table, restricted column, apology-like
  // wording) is shown inside the dialog, next to what the curator typed.
  const [serverError, setServerError] = useState<string | null>(null);
  // Values the server found that fit only this question (a name, an employee
  // number). While set, the primary button saves WITH them on purpose; editing
  // the SQL clears it so the next save is checked again.
  const [specificValues, setSpecificValues] = useState<string[] | null>(null);
  const canSubmit = diagnostic.trim().length > 0 && !saving;

  async function submit() {
    if (!canSubmit) return;
    setSaving(true);
    setServerError(null);
    try {
      await onSubmit(diagnostic.trim(), correctedSql.trim() || null, specificValues !== null);
      toast.success(
        inPrompts
          ? "Recorded. Future prompts on this topic will see the diagnosis."
          : "Recorded. It will reach prompts once reviewed feedback is turned on.",
      );
      onClose();
    } catch (err) {
      const flagged = specificValuesOf(err);
      if (flagged) {
        setSpecificValues(flagged.findings);
      } else {
        setServerError(err instanceof Error ? err.message : "Could not record the known mistake.");
      }
      setSaving(false);
    }
  }

  return (
    <Modal
      title="Record a known mistake"
      icon="alert"
      subtitle="Shown to the SQL model for future questions about the same topic and tables."
      size="lg"
      busy={saving}
      dirty={Boolean(diagnostic.trim() || correctedSql.trim())}
      onClose={onClose}
      footer={
        <>
          <span className="foot-note">The user&apos;s comment is not stored in the prompt — only what you write.</span>
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={saving}>Cancel</button>
          <button type="button" className="btn btn-primary" onClick={submit} disabled={!canSubmit}>
            {saving ? <Spinner size={13} /> : <Icon name="check" size={14} />}
            {saving ? " Saving…" : specificValues ? " Record with these values" : " Record"}
          </button>
        </>
      }
    >
      <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
        {serverError && (
          <div className="inline-banner" role="alert">
            <Icon name="alert" size={15} />
            <span>{serverError}</span>
          </div>
        )}
        {specificValues && (
          <div className="inline-banner" role="alert">
            <Icon name="alert" size={15} />
            <div>
              <div>
                The corrected SQL keeps values that look specific to this question. As an example it is shown for
                other questions, so a name or ID here can leak into their prompts and be copied for the wrong record.
              </div>
              <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
                {specificValues.map((f) => (
                  <li key={f} className="mono" style={{ fontSize: 12 }}>{f}</li>
                ))}
              </ul>
              <div style={{ marginTop: 6 }}>
                Remove them to make the pattern general, or keep them if they are part of the pattern.
              </div>
            </div>
          </div>
        )}
        <div>
          <div className="field-hint">Question</div>
          <div style={{ fontSize: 13 }}>{item.question}</div>
          {item.comment && (
            <div className="field-hint" style={{ marginTop: 6 }}>
              User&apos;s comment: <span style={{ color: "var(--text-muted)" }}>{item.comment}</span>
            </div>
          )}
          {item.sql && <SqlBlock sql={item.sql} />}
        </div>

        <div className="field">
          <div className="field-row">
            <label htmlFor="km-diagnostic">What was wrong with this SQL?</label>
            <span className="field-count">{diagnostic.length}/{MAX_DIAGNOSTIC}</span>
          </div>
          <textarea
            id="km-diagnostic"
            className="input"
            rows={3}
            maxLength={MAX_DIAGNOSTIC}
            placeholder="e.g. Employee profile answers must also return the current status, decoded through the ST lookup."
            value={diagnostic}
            onChange={(e) => setDiagnostic(e.target.value)}
            disabled={saving}
          />
          <span className="field-hint">
            State the fault and the right approach. Write it for every future question on this topic, not just this one.
          </span>
        </div>

        <div className="field">
          <div className="field-row">
            <label htmlFor="km-sql">Corrected SQL (optional)</label>
            <span className="field-count">{correctedSql.length}/{MAX_SQL}</span>
          </div>
          <textarea
            id="km-sql"
            className="input mono"
            rows={6}
            maxLength={MAX_SQL}
            placeholder="A verified SELECT that answers the question correctly — saved as a reviewed example."
            value={correctedSql}
            onChange={(e) => {
              setCorrectedSql(e.target.value);
              setSpecificValues(null);
            }}
            disabled={saving}
          />
          <span className="field-hint">
            One read-only query using this schema&apos;s documented tables. Run it first — it becomes an example for
            similar questions.
          </span>
        </div>
      </div>
    </Modal>
  );
}

/* ── Dismiss dialog ─────────────────────────────────────────────────────── */

function DismissModal({
  item,
  onClose,
  onSubmit,
}: {
  item: FeedbackReviewItem;
  onClose: () => void;
  onSubmit: (note: string | null) => Promise<void>;
}) {
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);

  async function submit() {
    setSaving(true);
    try {
      await onSubmit(note.trim() || null);
      toast.success("Dismissed.");
      onClose();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not dismiss the feedback.");
      setSaving(false);
    }
  }

  return (
    <Modal
      title="Dismiss feedback"
      icon="x"
      subtitle={item.question}
      size="md"
      busy={saving}
      dirty={Boolean(note.trim())}
      onClose={onClose}
      footer={
        <>
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={saving}>Cancel</button>
          <button type="button" className="btn btn-primary" onClick={submit} disabled={saving}>
            {saving ? <Spinner size={13} /> : <Icon name="check" size={14} />}
            {saving ? " Saving…" : " Dismiss"}
          </button>
        </>
      }
    >
      <div className="field">
        <div className="field-row">
          <label htmlFor="dismiss-note">Why (optional)</label>
          <span className="field-count">{note.length}/{MAX_NOTE}</span>
        </div>
        <textarea
          id="dismiss-note"
          className="input"
          rows={3}
          maxLength={MAX_NOTE}
          placeholder="e.g. The answer was right; the user expected a different period."
          value={note}
          onChange={(e) => setNote(e.target.value)}
          disabled={saving}
        />
      </div>
    </Modal>
  );
}
