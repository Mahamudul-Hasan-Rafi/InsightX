"use client";

/**
 * component/glossary/GlossaryTermModal.tsx
 *
 * M8 — Tools Glossary. Add/edit modal, opened from the "Add keyword" button
 * and each card's "Edit" button on web/app/glossary/page.tsx. Follows the
 * same createPortal + .overlay/.modal structure as
 * component/modal/ConfirmModal.tsx and component/insight/SaveInsightModal.tsx.
 *
 * Terms are datasource-scoped (mandatory "Schema" picker below) rather than
 * carrying a free-text related-tables hint — see api/app/db/models/
 * glossary.py's module docstring for why.
 *
 * Two separate useSWRMutation hooks (create/update) rather than one dynamic
 * one — isEdit is stable for the lifetime of the modal (a term is either
 * being edited or created, that never changes mid-session), mirroring
 * web/app/datasource/page.tsx's TableAnnotationView pattern of a separate
 * trigger per distinct operation.
 */

import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import useSWR from "swr";
import useSWRMutation from "swr/mutation";
import Icon from "@/app/component/common/Icon";
import { get, post, put } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";
import {
  getDatasources,
  getGlossaryTerms,
  putGlossaryTerm,
} from "@/config/url.config";
import type {
  GlossaryTerm,
  GlossaryTermCreatePayload,
  GlossaryTermUpdatePayload,
} from "@/lib/types/interface/features/glossary.interface";

// Lightweight local shape — same pattern web/app/insight/page.tsx uses for
// its own Datasource type, rather than importing the fuller
// DatasourceRecord from datasource.interface.ts for just these 4 fields.
interface DatasourceOption {
  id: string;
  name: string;
  default_schema: string | null;
  last_test_status: string | null;
}

interface GlossaryTermModalProps {
  /** Pass an existing term to edit it; omit/null to create a new one. */
  term?: GlossaryTerm | null;
  onClose: () => void;
  onSaved: (term: GlossaryTerm) => void;
}

export default function GlossaryTermModal({
  term,
  onClose,
  onSaved,
}: GlossaryTermModalProps) {
  const isEdit = !!term;
  const [mounted, setMounted] = useState(false);
  const [keyword, setKeyword] = useState(term?.keyword ?? "");
  const [longForm, setLongForm] = useState(term?.long_form ?? "");
  const [description, setDescription] = useState(term?.description ?? "");
  const [category, setCategory] = useState(term?.category ?? "");
  const [datasourceId, setDatasourceId] = useState(term?.datasource_id ?? "");

  // Only successfully-tested datasources are offered — same filter
  // web/app/insight/page.tsx's SourceSelector applies, since a term scoped
  // to a broken/untested connection has no schema worth referencing yet.
  const { data: dsData, isLoading: loadingDatasources } = useSWR<{
    data: DatasourceOption[];
  }>(getDatasources, get);
  const datasources = (dsData?.data ?? []).filter(
    (d) => d.last_test_status === "success",
  );

  const { trigger: triggerCreate, isMutating: creating } = useSWRMutation(
    getGlossaryTerms(),
    (url: string, { arg }: { arg: GlossaryTermCreatePayload }) =>
      post<GlossaryTerm, GlossaryTermCreatePayload>(url, arg),
  );
  const { trigger: triggerUpdate, isMutating: updating } = useSWRMutation(
    isEdit && term ? putGlossaryTerm(term.id) : null,
    (url: string, { arg }: { arg: GlossaryTermUpdatePayload }) =>
      put<GlossaryTerm, GlossaryTermUpdatePayload>(url, arg),
  );
  const saving = creating || updating;

  useEffect(() => {
    setMounted(true);
  }, []);
  if (!mounted) return null;

  async function handleSave() {
    const trimmedKeyword = keyword.trim();
    const trimmedDesc = description.trim();
    if (!trimmedKeyword) {
      toast.error("Give this term a keyword before saving.");
      return;
    }
    if (!trimmedDesc) {
      toast.error("A description is required.");
      return;
    }
    if (!datasourceId) {
      toast.error("Pick which datasource / schema this term belongs to.");
      return;
    }

    try {
      let saved: GlossaryTerm | undefined;
      if (isEdit && term) {
        const payload: GlossaryTermUpdatePayload = {
          keyword: trimmedKeyword,
          description: trimmedDesc,
          long_form: longForm.trim() || null,
          category: category.trim() || null,
          datasource_id: datasourceId,
        };
        saved = await triggerUpdate(payload);
        if (saved) toast.success("Term updated.");
      } else {
        const payload: GlossaryTermCreatePayload = {
          keyword: trimmedKeyword,
          description: trimmedDesc,
          long_form: longForm.trim() || null,
          category: category.trim() || null,
          datasource_id: datasourceId,
        };
        saved = await triggerCreate(payload);
        if (saved) toast.success("Term added.");
      }
      if (saved) {
        onSaved(saved);
        onClose();
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to save term");
    }
  }

  return createPortal(
    <div className="overlay" onClick={onClose}>
      <div
        className="modal"
        onClick={(e) => e.stopPropagation()}
        style={{ maxWidth: 520 }}
      >
        <div className="modal-head">
          <h2>{isEdit ? "Edit keyword" : "Add keyword"}</h2>
          <button className="icon-btn x" onClick={onClose} disabled={saving}>
            <Icon name="x" />
          </button>
        </div>
        <div
          style={{
            padding: "20px 24px 24px",
            display: "flex",
            flexDirection: "column",
            gap: 16,
          }}
        >
          <div className="row" style={{ gap: 12 }}>
            <div style={{ flex: 1 }}>
              <label
                style={{
                  display: "block",
                  fontSize: 12.5,
                  color: "var(--text-muted)",
                  marginBottom: 6,
                }}
              >
                Keyword *
              </label>
              <input
                className="annot-input"
                style={{ width: "100%" }}
                value={keyword}
                maxLength={100}
                placeholder="e.g. NPL"
                autoFocus
                onChange={(e) => setKeyword(e.target.value)}
              />
            </div>
            <div style={{ flex: 1 }}>
              <label
                style={{
                  display: "block",
                  fontSize: 12.5,
                  color: "var(--text-muted)",
                  marginBottom: 6,
                }}
              >
                Full form (optional)
              </label>
              <input
                className="annot-input"
                style={{ width: "100%" }}
                value={longForm}
                maxLength={255}
                placeholder="e.g. Non-Performing Loan"
                onChange={(e) => setLongForm(e.target.value)}
              />
            </div>
          </div>

          <div>
            <label
              style={{
                display: "block",
                fontSize: 12.5,
                color: "var(--text-muted)",
                marginBottom: 6,
              }}
            >
              Schema *
            </label>
            <select
              className="select"
              style={{ width: "100%" }}
              value={datasourceId}
              disabled={loadingDatasources}
              onChange={(e) => setDatasourceId(e.target.value)}
            >
              <option value="" disabled>
                {loadingDatasources
                  ? "Loading data sources…"
                  : "Select a data source / schema"}
              </option>
              {datasources.map((ds) => (
                <option key={ds.id} value={ds.id}>
                  {ds.name}
                  {ds.default_schema ? ` — ${ds.default_schema}` : ""}
                </option>
              ))}
            </select>
            <p
              style={{
                fontSize: 12,
                color: "var(--text-faint)",
                margin: "6px 0 0",
              }}
            >
              Which connected database this term applies to. The same keyword
              can have a different definition per data source.
            </p>
          </div>

          <div>
            <label
              style={{
                display: "block",
                fontSize: 12.5,
                color: "var(--text-muted)",
                marginBottom: 6,
              }}
            >
              Description *
            </label>
            <textarea
              className="annot-input"
              style={{
                width: "100%",
                minHeight: 90,
                resize: "vertical",
                fontFamily: "inherit",
              }}
              value={description}
              placeholder="Define how InsightX should interpret this term when it appears in a question…"
              onChange={(e) => setDescription(e.target.value)}
            />
          </div>

          <div className="row" style={{ gap: 12 }}>
            <div style={{ flex: 1 }}>
              <label
                style={{
                  display: "block",
                  fontSize: 12.5,
                  color: "var(--text-muted)",
                  marginBottom: 6,
                }}
              >
                Category (optional)
              </label>
              <input
                className="annot-input"
                style={{ width: "100%" }}
                value={category}
                maxLength={50}
                placeholder="e.g. Risk, Deposits, Accounts"
                onChange={(e) => setCategory(e.target.value)}
              />
            </div>
          </div>

          <div
            style={{
              display: "flex",
              gap: 8,
              justifyContent: "flex-end",
              marginTop: 4,
            }}
          >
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
              {saving ? "Saving…" : isEdit ? "Save changes" : "Add keyword"}
            </button>
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}
