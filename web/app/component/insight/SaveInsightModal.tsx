"use client";

/**
 * component/insight/SaveInsightModal.tsx
 *
 * The "Save as insight" modal, in both of its modes:
 *
 *   Create new report (M4)         →  POST /api/v1/insights/
 *   Update existing report (M5)    →  POST /api/v1/insights/{id}/versions
 *
 * Both modes regenerate the full report PDF from the CURRENT conversation
 * state — the difference is only whether the result becomes v1 of a new
 * insight or v{n+1} of an existing one. The backend loading and expectations
 * (LLM synthesis + PDF assembly, can be slow on a long conversation) are
 * identical, hence the shared "this can take a moment" copy.
 *
 * Wiring pattern follows the M9 SettingsModal — SWR for the list of existing
 * insights, explicit 4-type-parameter useSWRMutation for each write.
 */

import { useEffect, useState } from "react";
import type { ChangeEvent } from "react";
import { createPortal } from "react-dom";
import useSWR from "swr";
import useSWRMutation from "swr/mutation";

import Icon from "@/app/component/common/Icon";
import { get, post } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";
import {
  getInsights,
  postInsight,
  postInsightVersion,
} from "@/config/url.config";
import type {
  InsightDetail,
  InsightGeneratePayload,
  InsightListResult,
  InsightSummary,
  NewVersionPayload,
} from "@/lib/types/interface/features/insight.interface";

interface SaveInsightModalProps {
  /** The conversation whose CURRENT state will be rendered into the PDF. */
  conversationId: string;
  /** Default title for the create-new mode. Ignored in the update-existing mode. */
  defaultTitle: string;
  onClose: () => void;
  onSaved?: (insight: InsightDetail) => void;
}

type Mode = "new" | "update";

export default function SaveInsightModal({
  conversationId,
  defaultTitle,
  onClose,
  onSaved,
}: SaveInsightModalProps) {
  const [mounted, setMounted] = useState(false);
  useEffect(() => {
    setMounted(true);
  }, []);

  // ── UI state ─────────────────────────────────────────────────────────
  const [mode, setMode] = useState<Mode>("new");
  const [title, setTitle] = useState(defaultTitle.slice(0, 120));
  // Nullable: `null` means "auto-pick the first eligible one". A user
  // interaction (picking from the dropdown) turns it into an explicit string.
  // Keeping the auto-pick as DERIVED state — via effectiveSelectedId below —
  // avoids a setState-in-useEffect anti-pattern the linter flags.
  const [pickedInsightId, setPickedInsightId] = useState<string | null>(null);

  // ── Existing reports — for the "update existing" picker ──────────────
  // Filtered SERVER-SIDE to THIS SAME CHAT CONVERSATION, not just the same
  // datasource — a report's `conversation_id` always tracks whichever
  // conversation most recently regenerated its PDF (see
  // versioning_service.create_new_version), so restricting the picker to
  // conversation_id === conversationId means: a report can only ever be
  // updated from the conversation that produced its current version — never
  // from an unrelated chat that merely happens to share a datasource. The
  // backend enforces this same rule (see versioning_service.py), so hiding
  // ineligible reports here just means the picker can never offer an option
  // that would 403 on save.
  //
  // Filtering server-side (rather than fetching a fixed page and filtering
  // client-side) means a heavy user with 50+ total insights across ALL
  // conversations still sees an eligible-for-THIS-chat report even if it's
  // old enough to fall past a fixed page cutoff by created_at.
  const { data: insightsList, isLoading: insightsLoading } =
    useSWR<InsightListResult>(getInsights(50, 0, conversationId), get);

  const eligibleInsights: InsightSummary[] = insightsList?.items ?? [];

  // What the dropdown actually shows and what handleSave uses. Falls back to
  // the first eligible option when the user hasn't picked one explicitly, and
  // clears the moment that option disappears from the list (e.g. the fetched
  // list refreshed to something narrower). Derived, not stored — that's the
  // whole point of avoiding the setState-in-effect footgun.
  const effectiveSelectedId: string =
    pickedInsightId && eligibleInsights.some((it) => it.id === pickedInsightId)
      ? pickedInsightId
      : (eligibleInsights[0]?.id ?? "");

  function handlePickChange(e: ChangeEvent<HTMLSelectElement>) {
    setPickedInsightId(e.target.value || null);
  }

  // ── Mutations ────────────────────────────────────────────────────────
  const { trigger: triggerCreate, isMutating: creating } = useSWRMutation<
    InsightDetail,
    Error,
    string,
    InsightGeneratePayload
  >(postInsight, (url, { arg }) =>
    post<InsightDetail, InsightGeneratePayload>(url, arg),
  );

  // Keyed on a constant string, not the URL: the URL varies per invocation
  // (embeds the insight id). Same pattern as the "insight-delete" mutation.
  const { trigger: triggerNewVersion, isMutating: bumping } = useSWRMutation<
    InsightDetail,
    Error,
    string,
    { insightId: string } & NewVersionPayload
  >("insight-new-version", (_key, { arg }) =>
    post<InsightDetail, NewVersionPayload>(postInsightVersion(arg.insightId), {
      conversation_id: arg.conversation_id,
    }),
  );

  const busy = creating || bumping;

  if (!mounted) return null;

  async function handleSave() {
    try {
      if (mode === "new") {
        const trimmed = title.trim();
        if (!trimmed) {
          toast.error("Give this report a title before saving.");
          return;
        }
        const saved = await triggerCreate({
          conversation_id: conversationId,
          title: trimmed,
        });
        toast.success("Report saved.");
        onSaved?.(saved);
        onClose();
      } else {
        if (!effectiveSelectedId) {
          toast.error("Pick a report to update.");
          return;
        }
        const saved = await triggerNewVersion({
          insightId: effectiveSelectedId,
          conversation_id: conversationId,
        });
        toast.success(`Report updated — now v${saved.current_version}.`);
        onSaved?.(saved);
        onClose();
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to save report");
    }
  }

  return createPortal(
    <div className="overlay" onClick={busy ? undefined : onClose}>
      <div
        className="modal"
        onClick={(e) => e.stopPropagation()}
        style={{ maxWidth: 480 }}
      >
        <div className="modal-head">
          <h2>Save as insight</h2>
          <button className="icon-btn x" onClick={onClose} disabled={busy}>
            <Icon name="x" />
          </button>
        </div>

        <div style={{ padding: "18px 24px 22px" }}>
          {/* ── Mode selector ────────────────────────────────────────── */}
          <div
            role="radiogroup"
            aria-label="Save mode"
            style={{ display: "flex", gap: 8, marginBottom: 16 }}
          >
            <label style={radioLabelStyle(mode === "new")}>
              <input
                type="radio"
                name="save-mode"
                value="new"
                checked={mode === "new"}
                onChange={() => setMode("new")}
                disabled={busy}
                style={{ marginRight: 8 }}
              />
              <div>
                <div style={{ fontWeight: 700, fontSize: 12.5 }}>
                  Create new report
                </div>
                <div
                  style={{
                    fontSize: 11,
                    color: "var(--text-faint)",
                    marginTop: 2,
                  }}
                >
                  A brand-new report file with its own name.
                </div>
              </div>
            </label>

            <label style={radioLabelStyle(mode === "update")}>
              <input
                type="radio"
                name="save-mode"
                value="update"
                checked={mode === "update"}
                onChange={() => setMode("update")}
                disabled={busy || eligibleInsights.length === 0}
                style={{ marginRight: 8 }}
              />
              <div>
                <div style={{ fontWeight: 700, fontSize: 12.5 }}>
                  Update existing
                </div>
                <div
                  style={{
                    fontSize: 11,
                    color: "var(--text-faint)",
                    marginTop: 2,
                  }}
                >
                  {eligibleInsights.length === 0
                    ? "No reports were saved from this chat yet."
                    : `New version of ${
                        eligibleInsights.length === 1
                          ? "your report"
                          : "a report"
                      } from this chat.`}
                </div>
              </div>
            </label>
          </div>

          {/* ── Mode-specific body ──────────────────────────────────── */}
          {mode === "new" ? (
            <>
              <label
                htmlFor="insight-title"
                style={{
                  display: "block",
                  fontSize: 12.5,
                  color: "var(--text-muted)",
                  marginBottom: 6,
                }}
              >
                Report title
              </label>
              <input
                id="insight-title"
                className="annot-input"
                style={{ width: "100%", marginBottom: 16 }}
                value={title}
                maxLength={255}
                placeholder="e.g. Q2 loan portfolio review"
                autoFocus
                disabled={busy}
                onChange={(e) => setTitle(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !busy) handleSave();
                }}
              />
            </>
          ) : (
            <>
              <label
                htmlFor="insight-update-target"
                style={{
                  display: "block",
                  fontSize: 12.5,
                  color: "var(--text-muted)",
                  marginBottom: 6,
                }}
              >
                Which report to update
              </label>
              <select
                id="insight-update-target"
                className="annot-input"
                style={{ width: "100%", marginBottom: 8 }}
                value={effectiveSelectedId}
                onChange={handlePickChange}
                disabled={
                  busy || insightsLoading || eligibleInsights.length === 0
                }
              >
                {eligibleInsights.length === 0 && (
                  <option value="">
                    {insightsLoading
                      ? "Loading…"
                      : "No reports saved from this chat yet"}
                  </option>
                )}
                {eligibleInsights.map((ins) => (
                  <option key={ins.id} value={ins.id}>
                    {ins.title} (currently v{ins.current_version})
                  </option>
                ))}
              </select>
              <p
                style={{
                  margin: "0 0 10px",
                  fontSize: 11.5,
                  color: "var(--text-faint)",
                  lineHeight: 1.5,
                }}
              >
                The report keeps its name. A new PDF is generated from the
                current conversation and becomes the head version — previous
                versions stay in the History tab. Only reports previously saved
                from THIS chat are shown — a report can&apos;t be updated from a
                different conversation.
              </p>
            </>
          )}

          {busy && (
            <div
              className="row"
              style={{
                gap: 8,
                alignItems: "center",
                marginBottom: 14,
                fontSize: 12.5,
                color: "var(--text-faint)",
              }}
            >
              <span className="dots">
                <i />
                <i />
                <i />
              </span>
              {mode === "new"
                ? "Generating your report — this can take a moment for longer conversations…"
                : "Regenerating from the latest conversation state…"}
            </div>
          )}

          <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
            <button className="btn btn-ghost" onClick={onClose} disabled={busy}>
              Cancel
            </button>
            <button
              className="btn btn-primary"
              onClick={handleSave}
              disabled={busy || (mode === "update" && !effectiveSelectedId)}
            >
              {busy
                ? mode === "new"
                  ? "Saving…"
                  : "Updating…"
                : mode === "new"
                  ? "Save report"
                  : "Save as new version"}
            </button>
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}

function radioLabelStyle(selected: boolean): React.CSSProperties {
  return {
    flex: 1,
    display: "flex",
    alignItems: "flex-start",
    padding: "10px 12px",
    border: `1px solid ${selected ? "var(--accent, #2563eb)" : "var(--border-soft)"}`,
    borderRadius: 8,
    cursor: "pointer",
    background: selected ? "rgba(37, 99, 235, 0.06)" : "transparent",
    userSelect: "none",
  };
}
