"use client";

/*
 * StructuredAnnotationEditor — the reviewed business metadata of one table or
 * column (Phase D normalized annotations). Rendered inside a
 * MetadataAccordion card; saved by the page's "Save annotations" button.
 *
 * Same MetadataDraft in and out as before — only the presentation changed:
 *   * fields are grouped into titled sections (Meaning, Classification,
 *     Measurement, Values, Notes) on a two-column grid that folds to one
 *     column on narrow screens;
 *   * synonyms and business domains are chips, converted to and from the
 *     newline-separated draft text at the edge, so the stored format and the
 *     save path are untouched;
 *   * semantic role offers its suggestions as clickable chips plus free text
 *     (the old hidden <datalist> was easy to miss);
 *   * value semantics shows a live JSON status badge and can insert a template.
 */

import ChipInput, { chipsToLines, linesToChips } from "@/app/component/common/ChipInput";
import Icon from "@/app/component/common/Icon";
import { parseValueSemantics, type MetadataDraft, type MetadataField } from "@/lib/utils/annotation-metadata.utils";

const TABLE_ROLES = ["master", "transaction", "event", "lookup", "history", "summary", "bridge", "staging", "configuration", "other"];
const COLUMN_ROLES = ["identifier", "dimension", "measure", "date", "timestamp", "flag", "status", "code", "label", "key", "audit", "other"];

/** Inserted by "Insert template" — every key the backend understands. */
const VALUE_SEMANTICS_TEMPLATE = JSON.stringify(
  { valid_values: [], sentinel_values: {}, known_invalid_values: [], boolean_encoding: {}, code_domain: "" },
  null,
  2,
);

/** The fields an editor of this kind shows — also what the accordion counts. */
export function metadataFields(kind: "table" | "column"): MetadataField[] {
  return kind === "table"
    ? ["business_description", "synonyms", "semantic_role", "grain", "business_domains", "extended_annotation"]
    : ["business_description", "synonyms", "semantic_role", "unit", "temporal_role", "value_semantics", "extended_annotation"];
}

export default function StructuredAnnotationEditor({ kind, draft, onChange, disabled }: {
  kind: "table" | "column";
  draft: MetadataDraft;
  onChange: (patch: Partial<MetadataDraft>) => void;
  disabled: boolean;
}) {
  let jsonError = "";
  try { parseValueSemantics(draft.value_semantics); }
  catch (error) { jsonError = error instanceof Error ? error.message : "Invalid JSON"; }
  const roles = kind === "table" ? TABLE_ROLES : COLUMN_ROLES;

  /** One labelled text field with a hint under it. */
  function field(name: MetadataField, label: string, hint: string, rows = 1, maxLength?: number, placeholder?: string) {
    return (
      <div className="field" key={name}>
        <label>{label}</label>
        <textarea className="input" value={draft[name]} disabled={disabled} rows={rows}
          maxLength={maxLength} placeholder={placeholder} aria-label={label}
          onChange={e => onChange({ [name]: e.target.value })}
          style={{ resize: "vertical", fontSize: 13 }} />
        <span className="field-hint">{hint}</span>
      </div>
    );
  }

  /** A list field edited as chips but stored as newline-separated text. */
  function chips(name: MetadataField, label: string, hint: string, placeholder: string) {
    return (
      <div className="field" key={name}>
        <label>{label}</label>
        <ChipInput value={linesToChips(draft[name])} disabled={disabled} placeholder={placeholder}
          ariaLabel={label} maxLength={255}
          onChange={next => onChange({ [name]: chipsToLines(next) })} />
        <span className="field-hint">{hint}</span>
      </div>
    );
  }

  return (
    <div style={{ paddingTop: 14 }}>
      <div className="modal-grid even">
        {/* ── Meaning ───────────────────────────────────────────────────── */}
        <div className="form-section">
          <div className="form-section-title"><Icon name="doc" size={12} /> Meaning</div>
          {field("business_description", "Business description", `A concise, reviewed definition of this ${kind}.`, 3, undefined,
            kind === "table" ? "e.g. One row per employee leave application." : "e.g. Date the leave starts (inclusive).")}
          {chips("synonyms", "Synonyms", "Words people use for it. Enter or comma adds one.", "e.g. staff, personnel")}
        </div>

        {/* ── Classification ─────────────────────────────────────────────── */}
        <div className="form-section">
          <div className="form-section-title"><Icon name="filter" size={12} /> Classification</div>
          <div className="field">
            <label>Semantic role</label>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
              {roles.map(role => (
                <button key={role} type="button" disabled={disabled}
                  className={`chip-option${draft.semantic_role === role ? " on" : ""}`}
                  aria-pressed={draft.semantic_role === role}
                  onClick={() => onChange({ semantic_role: draft.semantic_role === role ? "" : role })}>
                  {role}
                </button>
              ))}
            </div>
            <input className="input" value={draft.semantic_role} disabled={disabled} maxLength={100}
              placeholder="…or type another role" aria-label="Semantic role"
              onChange={e => onChange({ semantic_role: e.target.value })} />
          </div>
          {kind === "table" && field("grain", "Grain", "What exactly one row represents.", 1, undefined, "e.g. one employee per pay period")}
          {kind === "table" && chips("business_domains", "Business domains", "Areas of the business this table serves.", "e.g. payroll, attendance")}
          {kind === "column" && (
            <div className="modal-grid even" style={{ gap: 12 }}>
              {field("unit", "Unit", "What the number is measured in.", 1, 255, "days, BDT, percent")}
              {field("temporal_role", "Temporal role", "How the date is used.", 1, 100, "effective date, pay period")}
            </div>
          )}
        </div>

        {/* ── Values (columns only) ──────────────────────────────────────── */}
        {kind === "column" && (
          <div className="form-section">
            <div className="form-section-title"><Icon name="code" size={12} /> Values</div>
            <div className="field">
              <div className="field-row" style={{ alignItems: "center" }}>
                <label>Value semantics (JSON)</label>
                <span style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
                  {draft.value_semantics.trim() && (
                    jsonError
                      ? <span className="pill pill-red" style={{ fontSize: 10.5 }}>Invalid</span>
                      : <span className="pill pill-green" style={{ fontSize: 10.5 }}>Valid JSON</span>
                  )}
                  {!draft.value_semantics.trim() && !disabled && (
                    <button type="button" className="btn btn-ghost btn-sm" style={{ padding: "2px 8px", fontSize: 11.5 }}
                      onClick={() => onChange({ value_semantics: VALUE_SEMANTICS_TEMPLATE })}>
                      <Icon name="plus" size={11} /> Insert template
                    </button>
                  )}
                </span>
              </div>
              <textarea className="input mono" value={draft.value_semantics} disabled={disabled} rows={6}
                placeholder={'{ "code_domain": "CT", "boolean_encoding": { "Y": true, "N": false } }'}
                aria-invalid={!!jsonError} aria-label="Value semantics (JSON)"
                onChange={e => onChange({ value_semantics: e.target.value })}
                style={{ resize: "vertical", fontSize: 12 }} />
              {jsonError
                ? <span className="field-error" role="alert">{jsonError}</span>
                : <span className="field-hint">Keys: valid_values, sentinel_values, known_invalid_values, boolean_encoding, code_domain.</span>}
            </div>
          </div>
        )}

        {/* ── Notes ──────────────────────────────────────────────────────── */}
        <div className="form-section">
          <div className="form-section-title"><Icon name="edit" size={12} /> Notes</div>
          {field("extended_annotation", "Extended annotation", "Operational detail, edge cases and examples.", kind === "column" ? 6 : 4)}
        </div>
      </div>
      <p className="field-hint" style={{ margin: "14px 0 0" }}>
        Saved with <b>Save annotations</b>. Clearing a field removes only that value. Data-quality notes and join rules live in
        their own sections.
      </p>
    </div>
  );
}
