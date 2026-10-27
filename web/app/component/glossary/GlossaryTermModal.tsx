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
 *
 * RESOLVES TO CODES (ORBHRM accuracy plan, Phase B2)
 *   An optional section binds the term to EXACT lookup codes from the indexed
 *   code catalog (Datasource page -> Code Annotations). A bound term is matched
 *   automatically against every question for its datasource and becomes a
 *   hard constraint in SQL generation — e.g. "sick leave" -> leave type 003
 *   MEDICAL LEAVE, not the literally-named SICK LEAVE codes. Because it
 *   overrides what the model would otherwise pick, it should only be set by
 *   someone who knows the organisation's convention. Code checks against the
 *   catalog come back as advisory warnings and never block the save.
 */

import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import useSWR from "swr";
import useSWRMutation from "swr/mutation";
import Icon from "@/app/component/common/Icon";
import { get, post, put } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";
import { useDatasources } from "@/lib/hooks/useDatasources";
import {
  getCodeDomains,
  getGlossaryTerms,
  putGlossaryTerm,
} from "@/config/url.config";
import type {
  GlossaryTerm,
  GlossaryTermCreatePayload,
  GlossaryTermUpdatePayload,
  ResolvesTo,
} from "@/lib/types/interface/features/glossary.interface";
import type { CodeDomainListResult } from "@/lib/types/interface/features/codeDomain.interface";

/** Enough to list every domain of a catalog like ORBHRM PYCODMAS (76) in one page. */
const DOMAIN_PICKER_LIMIT = 500;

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

  // ── Phase B2 — code binding state ────────────────────────────────────────
  const initialBinding = term?.resolves_to ?? null;
  const [bindEnabled, setBindEnabled] = useState(!!initialBinding);
  // Domain identity is (table, discriminator, value) — the same natural key
  // the backend's catalog check uses — encoded as one select value.
  const [domainKey, setDomainKey] = useState(
    initialBinding
      ? `${initialBinding.table}|${initialBinding.discriminator}|${initialBinding.discriminator_value}`
      : "",
  );
  const [codesText, setCodesText] = useState((initialBinding?.codes ?? []).join(", "));
  const [bindNote, setBindNote] = useState(initialBinding?.note ?? "");

  // Only successfully-tested datasources are offered — same filter
  // web/app/insight/page.tsx's SourceSelector applies, since a term scoped
  // to a broken/untested connection has no schema worth referencing yet.
  // Shared hook — see useDatasources' docstring for why every consumer of
  // this endpoint must go through one fetcher (SWR caches by key alone, so
  // competing fetchers on the same key corrupt each other's shape).
  const { datasources, isLoading: loadingDatasources } = useDatasources({
    connectedOnly: true,
  });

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

  // The code catalog for the chosen datasource's schema — fetched only once
  // the binding section is opened, since most terms never use it.
  const selectedDs = datasources.find((d) => d.id === datasourceId);
  const bindSchema = selectedDs?.default_schema ?? "";
  const { data: domainList, isLoading: domainsLoading } = useSWR<CodeDomainListResult>(
    bindEnabled && datasourceId && bindSchema
      ? // Bindings target CATEGORY domains only (discriminator semantics);
        // hierarchy groups reuse those columns with a different meaning.
        getCodeDomains(datasourceId, bindSchema, DOMAIN_PICKER_LIMIT, 0, "", false, "category")
      : null,
    get,
  );
  const selectedDomain = useMemo(
    () =>
      domainList?.items.find(
        (d) => `${d.table_name}|${d.discriminator_column}|${d.discriminator_value}` === domainKey,
      ),
    [domainList, domainKey],
  );
  const selectedCodes = codesText
    .split(",")
    .map((c) => c.trim())
    .filter(Boolean);

  function toggleCode(code: string) {
    const next = selectedCodes.includes(code)
      ? selectedCodes.filter((c) => c !== code)
      : [...selectedCodes, code];
    setCodesText(next.join(", "));
  }

  /** The binding to send, or null when disabled / incomplete. */
  function buildBinding(): ResolvesTo | null {
    if (!bindEnabled || !domainKey || selectedCodes.length === 0) return null;
    const [table, discriminator, discriminatorValue] = domainKey.split("|");
    return {
      table,
      discriminator,
      discriminator_value: discriminatorValue,
      // Taken from the catalog when available; the stored binding otherwise
      // (e.g. the catalog was re-indexed without this domain).
      code_column: selectedDomain?.code_column ?? initialBinding?.code_column ?? "",
      codes: selectedCodes,
      note: bindNote.trim() || null,
    };
  }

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
    const binding = buildBinding();
    if (bindEnabled && (!binding || !binding.code_column)) {
      toast.error("Choose a code annotation and at least one code, or turn off the code binding.");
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
          // Explicit null CLEARS an existing binding; otherwise send the new one.
          resolves_to: binding,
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
          ...(binding ? { resolves_to: binding } : {}),
        };
        saved = await triggerCreate(payload);
        if (saved) toast.success("Term added.");
      }
      if (saved) {
        // Advisory catalog checks (e.g. a code that does not exist in the
        // domain) — surfaced, never blocking.
        (saved.resolves_to_warnings ?? []).forEach((w) => toast.info(w));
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
            maxHeight: "calc(100vh - 120px)",
            overflowY: "auto",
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

          {/* ── Phase B2 — bind this term to exact lookup codes ────────── */}
          <div className="card card-pad" style={{ background: "var(--surface-2)" }}>
            <label className="row" style={{ gap: 8, alignItems: "center", fontSize: 12.5, cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={bindEnabled}
                onChange={(e) => setBindEnabled(e.target.checked)}
              />
              <span>
                <b>Resolves to specific codes</b>{" "}
                <span className="faint">(optional)</span>
              </span>
            </label>
            <p style={{ fontSize: 12, color: "var(--text-faint)", margin: "6px 0 0" }}>
              Pins what this phrase means in your organisation, e.g. “sick leave” means leave code 003.
              It is applied automatically to every matching question and enforced as a hard rule — only
              set it when the mapping is confirmed.
            </p>

            {bindEnabled && (
              <div style={{ display: "flex", flexDirection: "column", gap: 10, marginTop: 12 }}>
                {!datasourceId ? (
                  <span className="faint" style={{ fontSize: 12.5 }}>Pick a schema above first.</span>
                ) : domainsLoading ? (
                  <span className="faint" style={{ fontSize: 12.5 }}>Loading code annotations…</span>
                ) : !domainList?.items.length ? (
                  <span className="faint" style={{ fontSize: 12.5 }}>
                    No code annotations are indexed for this schema — declare a lookup table on the Data Source
                    page’s Code Annotations tab first.
                  </span>
                ) : (
                  <>
                    <select
                      className="select"
                      style={{ width: "100%" }}
                      value={domainKey}
                      onChange={(e) => {
                        setDomainKey(e.target.value);
                        setCodesText("");
                      }}
                    >
                      <option value="">Select a code annotation</option>
                      {domainList.items.map((d) => {
                        const key = `${d.table_name}|${d.discriminator_column}|${d.discriminator_value}`;
                        return (
                          <option key={d.id} value={key}>
                            {d.domain_label ?? `${d.discriminator_column} = ${d.discriminator_value}`}
                            {` (${d.table_name}, ${d.value_count} codes)`}
                          </option>
                        );
                      })}
                    </select>

                    {selectedDomain && (
                      <div style={{ maxHeight: 160, overflowY: "auto", fontSize: 12.5 }}>
                        {selectedDomain.values.map((v) => (
                          <label key={v.code} className="row" style={{ gap: 6, alignItems: "center" }}>
                            <input
                              type="checkbox"
                              checked={selectedCodes.includes(v.code)}
                              onChange={() => toggleCode(v.code)}
                            />
                            <span className="mono">{v.code}</span> {v.label}
                          </label>
                        ))}
                        {selectedDomain.values_truncated && (
                          <span className="faint">
                            Showing the first {selectedDomain.values.length} of {selectedDomain.value_count} —
                            type other codes below.
                          </span>
                        )}
                      </div>
                    )}

                    <input
                      className="annot-input mono"
                      style={{ width: "100%" }}
                      value={codesText}
                      placeholder="Codes, comma-separated (e.g. 003)"
                      onChange={(e) => setCodesText(e.target.value)}
                    />
                    <input
                      className="annot-input"
                      style={{ width: "100%" }}
                      value={bindNote}
                      maxLength={1000}
                      placeholder="Why, e.g. Org convention: sick leave means Medical Leave, not the SICK LEAVE codes"
                      onChange={(e) => setBindNote(e.target.value)}
                    />
                  </>
                )}
              </div>
            )}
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
