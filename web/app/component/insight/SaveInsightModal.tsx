"use client";

/**
 * component/insight/SaveInsightModal.tsx
 *
 * M4 — Create Insight / US 111863: "Save as Insight" button + title modal.
 *
 * Mounted from web/app/insight/page.tsx's QueryResultCard — appears after a
 * successful chat query, lets the user name the result, and POSTs it to
 * /api/v1/insights/. Follows the exact same createPortal + .overlay/.modal
 * structure as component/modal/ConfirmModal.tsx so it looks native to the
 * rest of the app without introducing a new modal pattern.
 */

import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import useSWRMutation from "swr/mutation";
import Icon from "@/app/component/common/Icon";
import { post } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";
import { postInsight } from "@/config/url.config";
import type {
  InsightCreatePayload,
  InsightDetail,
  ResultSnapshot,
} from "@/lib/types/interface/features/insight.interface";

interface SaveInsightModalProps {
  defaultTitle: string;
  nlQuery: string;
  sql: string;
  datasourceId: string;
  schemaName: string | null;
  chartType: string;
  resultSchema: ResultSnapshot;
  sourceConversationId?: string | null;
  sourceMessageId?: string | null;
  onClose: () => void;
  /** Called after a successful save — e.g. to refresh the sidebar's "Saved" list. */
  onSaved?: (insight: InsightDetail) => void;
}

export default function SaveInsightModal({
  defaultTitle,
  nlQuery,
  sql,
  datasourceId,
  schemaName,
  chartType,
  resultSchema,
  sourceConversationId,
  sourceMessageId,
  onClose,
  onSaved,
}: SaveInsightModalProps) {
  const [mounted, setMounted] = useState(false);
  const [title, setTitle] = useState(defaultTitle.slice(0, 120));

  const { trigger: triggerSave, isMutating: saving } = useSWRMutation(
    postInsight,
    (url: string, { arg }: { arg: InsightCreatePayload }) =>
      post<InsightDetail, InsightCreatePayload>(url, arg),
  );

  useEffect(() => {
    setMounted(true);
  }, []);
  if (!mounted) return null;

  async function handleSave() {
    const trimmed = title.trim();
    if (!trimmed) {
      toast.error("Give this insight a title before saving.");
      return;
    }
    try {
      const payload: InsightCreatePayload = {
        title: trimmed,
        nl_query: nlQuery,
        sql,
        datasource_id: datasourceId,
        schema_name: schemaName,
        chart_type: chartType,
        result_schema: resultSchema,
        source_conversation_id: sourceConversationId ?? null,
        source_message_id: sourceMessageId ?? null,
      };
      const saved = await triggerSave(payload);
      toast.success("Saved to Insights.");
      onSaved?.(saved);
      onClose();
    } catch (err) {
      toast.error(
        err instanceof Error ? err.message : "Failed to save insight",
      );
    }
  }

  return createPortal(
    <div className="overlay" onClick={onClose}>
      <div
        className="modal"
        onClick={(e) => e.stopPropagation()}
        style={{ maxWidth: 440 }}
      >
        <div className="modal-head">
          <h2>Save as insight</h2>
          <button className="icon-btn x" onClick={onClose} disabled={saving}>
            <Icon name="x" />
          </button>
        </div>
        <div style={{ padding: "20px 24px 24px" }}>
          <label
            htmlFor="insight-title"
            style={{
              display: "block",
              fontSize: 12.5,
              color: "var(--text-muted)",
              marginBottom: 6,
            }}
          >
            Title
          </label>
          <input
            id="insight-title"
            className="annot-input"
            style={{ width: "100%", marginBottom: 18 }}
            value={title}
            maxLength={255}
            placeholder="e.g. Q2 deposits by branch"
            autoFocus
            onChange={(e) => setTitle(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !saving) handleSave();
            }}
          />
          <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
            <button
              className="btn btn-ghost"
              onClick={onClose}
              disabled={saving}
            >
              Cancel
            </button>
            <button
              className="btn btn-primary"
              onClick={handleSave}
              disabled={saving}
            >
              {saving ? "Saving…" : "Save insight"}
            </button>
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}
