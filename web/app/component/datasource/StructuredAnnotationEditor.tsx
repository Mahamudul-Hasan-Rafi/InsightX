"use client";

import { useId } from "react";
import { parseValueSemantics, type MetadataDraft, type MetadataField } from "@/lib/utils/annotation-metadata.utils";

const TABLE_ROLES = ["master", "transaction", "event", "lookup", "history", "summary", "bridge", "staging", "configuration", "other"];
const COLUMN_ROLES = ["identifier", "dimension", "measure", "date", "timestamp", "flag", "status", "code", "label", "key", "audit", "other"];

export default function StructuredAnnotationEditor({ kind, draft, onChange, disabled }: {
  kind: "table" | "column";
  draft: MetadataDraft;
  onChange: (patch: Partial<MetadataDraft>) => void;
  disabled: boolean;
}) {
  const id = useId();
  let jsonError = "";
  try { parseValueSemantics(draft.value_semantics); }
  catch (error) { jsonError = error instanceof Error ? error.message : "Invalid JSON"; }
  function field(name: MetadataField, label: string, hint: string, rows = 1, maxLength?: number) {
    return <label key={name} style={{ display: "grid", gap: 5, fontSize: 12 }}>
      <span style={{ fontWeight: 600 }}>{label}</span>
      <textarea className="input" value={draft[name]} disabled={disabled} rows={rows}
        maxLength={maxLength} placeholder={hint} aria-label={label}
        onChange={e => onChange({ [name]: e.target.value })}
        style={{ width: "100%", resize: "vertical", fontSize: 12 }} />
    </label>;
  }
  return <div style={{ display: "grid", gap: 12, paddingTop: 12 }}>
    <p className="faint" style={{ fontSize: 12, margin: 0 }}>
      Add reviewed business meaning. Fields are optional. Keep quality notes in Data quality and join rules in Relationships.
    </p>
    {field("business_description", "Business description", "A concise definition of this " + kind, 2)}
    {field("synonyms", "Synonyms", "One business term per line", 3)}
    {kind === "table" && field("grain", "Grain", "What one row represents")}
    <label style={{ display: "grid", gap: 5, fontSize: 12 }}>
      <span style={{ fontWeight: 600 }}>Semantic role</span>
      <input className="input" value={draft.semantic_role} disabled={disabled} maxLength={100}
        list={id + "-roles"} placeholder="Choose a suggestion or enter a role"
        onChange={e => onChange({ semantic_role: e.target.value })} />
      <datalist id={id + "-roles"}>
        {(kind === "table" ? TABLE_ROLES : COLUMN_ROLES).map(role => <option key={role} value={role} />)}
      </datalist>
    </label>
    {kind === "table" && field("business_domains", "Business domains", "One domain per line", 2)}
    {kind === "column" && <>
      {field("unit", "Unit", "e.g. days, BDT, percent", 1, 255)}
      {field("temporal_role", "Temporal role", "e.g. effective date, pay period, valid from", 1, 100)}
      <label style={{ display: "grid", gap: 5, fontSize: 12 }}>
        <span style={{ fontWeight: 600 }}>Value semantics (JSON)</span>
        <textarea className="input mono" value={draft.value_semantics} disabled={disabled} rows={5}
          placeholder={'{ "code_domain": "CT", "boolean_encoding": { "Y": true, "N": false } }'}
          aria-invalid={!!jsonError} aria-describedby={jsonError ? id + "-json-error" : undefined}
          onChange={e => onChange({ value_semantics: e.target.value })}
          style={{ width: "100%", resize: "vertical", fontSize: 12 }} />
        {jsonError && <span id={id + "-json-error"} role="alert" style={{ color: "var(--danger)" }}>{jsonError}</span>}
        <span className="faint">Optional keys: valid_values, sentinel_values, known_invalid_values, boolean_encoding, code_domain.</span>
      </label>
    </>}
    {field("extended_annotation", "Extended annotation", "Detailed operational meaning and examples", 4)}
    <span className="faint" style={{ fontSize: 11 }}>Save with the Save annotations button. Clearing a field removes only that structured value.</span>
  </div>;
}
